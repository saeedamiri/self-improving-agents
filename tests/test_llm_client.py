"""Unit tests for LLMClient with a fake transport (no network)."""

from types import SimpleNamespace

from pydantic import BaseModel

from sia.config import load_settings
from sia.llm.client import LLMClient
from sia.schemas import ChatMessage


class Answer(BaseModel):
    value: int
    label: str



def _yaml_role(role: str):
    """Whatever config/settings.yaml currently assigns to a role.

    These tests assert PRECEDENCE - a tuned policy or a runtime override beats
    the static config - not which provider happens to ship as the default.
    They used to hardcode "zen"/"x-preview-f-free", so WP-19's change of the
    shipped default to local Ollama broke them for entirely the wrong reason.
    """
    return load_settings(env_file=None).role(role)


def _fake_client(responses: list[str]):
    calls = {"n": 0}

    class _Completions:
        async def create(self, **kwargs):
            calls["n"] += 1
            content = responses[calls["n"] - 1] if calls["n"] <= len(responses) else responses[-1]
            message = SimpleNamespace(content=content)
            usage = SimpleNamespace(prompt_tokens=5, completion_tokens=7, total_tokens=12)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    return _Client(), calls


def _client_with(monkeypatch, responses):
    settings = load_settings(env_file=None)
    fake, calls = _fake_client(responses)
    monkeypatch.setattr(LLMClient, "_client_for", lambda self, provider: fake)
    client = LLMClient(settings)
    return client, calls


async def test_complete_returns_response(monkeypatch):
    client, calls = _client_with(monkeypatch, ["hello world"])
    resp = await client.complete([ChatMessage(role="user", content="hi")])
    assert resp.content == "hello world"
    assert resp.usage.total_tokens == 12
    assert calls["n"] == 1


async def test_structured_parses_fenced_json(monkeypatch):
    raw = '```json\n{"value": 42, "label": "answer"}\n```'
    client, _ = _client_with(monkeypatch, [raw])
    result = await client.complete_structured(
        Answer, [ChatMessage(role="user", content="?")]
    )
    assert result.value == 42
    assert result.label == "answer"


async def test_structured_retries_after_invalid_json(monkeypatch):
    responses = ["sorry I cannot", '{"value": 1, "label": "ok"}']
    client, calls = _client_with(monkeypatch, responses)
    result = await client.complete_structured(
        Answer, [ChatMessage(role="user", content="?")]
    )
    assert result.value == 1
    assert calls["n"] == 2  # first attempt failed validation, second succeeded


# -- Stage 8 serving overlay (VERIFIER_AUDIT_2026-08-26 C1) -------------------


def test_active_policy_overrides_route_and_provider(monkeypatch, tmp_path):
    """An approved+canaried tuned route must actually SERVE: the client
    resolves provider and primary model from ActivePolicyStore, not just
    static settings. Rollback (entry removal) restores the baseline."""
    from sia.core.tuning import registries as reg
    from sia.core.tuning.registries import ActivePolicyStore

    root = tmp_path / "models"
    monkeypatch.setattr(reg, "MODELS_DIR", root)
    settings = load_settings(env_file=None)
    client = LLMClient(settings)

    baseline = _yaml_role("coder")
    assert client._primary_provider("coder") == baseline.provider
    assert client._route_for("coder").models[0] == baseline.model

    ActivePolicyStore(root=root).apply(
        "coder",
        {"provider": "ollama", "model": "sia-coder-lora-v1"},
        fallback_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_name="c-demo",
    )
    assert client._primary_provider("coder") == "ollama"
    settings.roles["coder"].route = ["x-preview-f-free"]  # configured fallback
    route = client._route_for("coder")
    assert route.models[0] == "sia-coder-lora-v1"
    # Configured fallbacks stay reachable behind the tuned primary.
    assert route.models[1] == "x-preview-f-free"

    ActivePolicyStore(root=root).rollback("coder")
    assert client._primary_provider("coder") == baseline.provider
    assert client._route_for("coder").models[0] == baseline.model


def test_active_policy_unknown_provider_is_ignored(monkeypatch, tmp_path):
    """An overlay naming a provider absent from settings fails closed to the
    configured route instead of producing an unresolvable serving target."""
    from sia.core.tuning import registries as reg
    from sia.core.tuning.registries import ActivePolicyStore

    root = tmp_path / "models"
    monkeypatch.setattr(reg, "MODELS_DIR", root)
    ActivePolicyStore(root=root).apply(
        "coder",
        {"provider": "does-not-exist", "model": "ghost"},
        fallback_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_name="c-ghost",
    )
    client = LLMClient(load_settings(env_file=None))
    baseline = _yaml_role("coder")
    assert client._primary_provider("coder") == baseline.provider
    assert client._route_for("coder").models[0] == baseline.model


# -- WP-05: runtime-configurable provider keys / role routes -----------------


def _client_with_runtime_store(tmp_path):
    from sia.core.runtime_settings import RuntimeSettingsStore

    settings = load_settings(env_file=None)
    client = LLMClient(settings)
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    client._runtime_store = store  # pre-seed the lazy-loaded cache slot
    return client, store


def test_runtime_provider_key_used_over_yaml(tmp_path, monkeypatch):
    """A runtime override for a provider ALREADY in settings.yaml supplies
    just a fresh key; base_url still comes from YAML."""
    client, store = _client_with_runtime_store(tmp_path)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    store.put_provider("zen", base_url="", api_key="sk-runtime-override")
    base_url, api_key = client._effective_provider("zen")
    assert base_url == "https://opencode.ai/zen/v1"  # from YAML
    assert api_key == "sk-runtime-override"  # from runtime override, not env


def test_runtime_provider_brand_new_not_in_yaml(tmp_path):
    """An operator can define a wholly new OpenAI-compatible provider at
    runtime - not just override a key for one already in settings.yaml."""
    client, store = _client_with_runtime_store(tmp_path)
    store.put_provider("groq", base_url="https://api.groq.com/openai/v1", api_key="sk-groq")
    base_url, api_key = client._effective_provider("groq")
    assert base_url == "https://api.groq.com/openai/v1"
    assert api_key == "sk-groq"


def test_client_cache_invalidates_on_key_change(tmp_path):
    """WP-05's actual requirement: a key change takes effect on the NEXT
    call, no restart - the cached AsyncOpenAI client must be rebuilt, not
    frozen with the old key for the process lifetime."""
    client, store = _client_with_runtime_store(tmp_path)
    store.put_provider("groq", base_url="https://api.groq.com/openai/v1", api_key="sk-old")
    first = client._client_for("groq")
    assert first.api_key == "sk-old"

    store.put_provider("groq", base_url="https://api.groq.com/openai/v1", api_key="sk-new")
    second = client._client_for("groq")
    assert second.api_key == "sk-new"
    assert second is not first  # rebuilt, not the stale cached client

    # unchanged key -> same cached client, not rebuilt every call
    third = client._client_for("groq")
    assert third is second


def test_runtime_role_override_wins_over_yaml(tmp_path):
    client, store = _client_with_runtime_store(tmp_path)
    assert client._primary_provider("planner") == _yaml_role("planner").provider

    store.put_role("planner", provider="myopenai", model="gpt-4o-mini")
    assert client._primary_provider("planner") == "myopenai"
    assert client._route_for("planner").models[0] == "gpt-4o-mini"


def test_runtime_role_override_wins_over_tuned_route(tmp_path, monkeypatch):
    """An explicit runtime operator choice outranks an automated Stage 8
    governance promotion - see LLMClient._runtime_role_override's docstring
    for the reasoning."""
    from sia.core.tuning import registries as reg
    from sia.core.tuning.registries import ActivePolicyStore

    root = tmp_path / "models"
    monkeypatch.setattr(reg, "MODELS_DIR", root)
    ActivePolicyStore(root=root).apply(
        "coder",
        {"provider": "ollama", "model": "sia-coder-lora-v1"},
        fallback_route={"provider": "zen", "model": "x-preview-f-free"},
        candidate_name="c-demo",
    )
    client, store = _client_with_runtime_store(tmp_path)
    assert client._primary_provider("coder") == "ollama"  # tuned overlay, no runtime override yet

    store.put_role("coder", provider="myopenai", model="gpt-4o")
    assert client._primary_provider("coder") == "myopenai"
    assert client._route_for("coder").models[0] == "gpt-4o"


def test_runtime_role_override_unknown_provider_fails_loudly(tmp_path):
    """Unlike the tuned-route overlay (which fails closed silently, since
    it's an automated governance decision), a runtime role override is an
    explicit operator action - a typo'd provider name should surface as a
    typed error the operator notices, not silently fall back to a
    different provider they didn't ask for."""
    from sia.llm.client import LLMError

    client, store = _client_with_runtime_store(tmp_path)
    store.put_role("planner", provider="does-not-exist", model="ghost")
    assert client._primary_provider("planner") == "does-not-exist"
    try:
        client._client_for("does-not-exist")
        raise AssertionError("expected LLMError")
    except LLMError as err:
        assert "does-not-exist" in str(err)
