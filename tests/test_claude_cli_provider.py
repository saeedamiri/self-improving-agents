"""Claude through the local Claude Code CLI, as a selectable LLM provider.

Driven against `tests/fixtures/fake_claude.py`, which records what the CLI
actually received. What these pin:

- the CLI is stripped to a completion endpoint (no tools, no CLAUDE.md, a
  replaced system prompt, an empty cwd) and routed like any other provider;
- open models stay the default - Claude is used only when a role names it;
- a Claude auth token belongs to ONE run: only that run's calls see it, it is
  dropped at the human gate and when the run ends, and it is never stored,
  echoed, or allowed to fall back to a paid API key.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr

from sia.config import ProviderConfig, RoleModel, Settings, load_settings
from sia.llm.claude_cli import (
    ClaudeCliClient,
    ClaudeCliError,
    RunToken,
    bind_run_token,
    current_token,
    render_prompt,
    subprocess_env,
)
from sia.llm.client import ErrorClass, LLMClient, LLMError
from sia.schemas import ChatMessage

FAKE = [sys.executable, str(Path(__file__).parent / "fixtures" / "fake_claude.py")]


@pytest.fixture
def cli_log(tmp_path, monkeypatch) -> Path:
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    # The runtime-settings overlay must not leak the developer's own roles in.
    import sia.core.runtime_settings as rs

    monkeypatch.setattr(rs, "_default_path", lambda: tmp_path / "runtime_settings.json")
    return log


def _calls(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _settings(**limits) -> Settings:
    s = Settings(
        providers={
            "ollama": ProviderConfig(base_url="http://localhost:11434/v1"),
            "claude": ProviderConfig(kind="claude_cli", command=FAKE),
        },
        roles={
            "default": RoleModel(provider="ollama", model="qwen2.5-coder:7b"),
            "coder": RoleModel(provider="claude", model="claude-haiku-4-5-20251001"),
        },
    )
    s.limits.llm_max_retries = limits.get("retries", 1)
    s.limits.llm_timeout_seconds = limits.get("timeout", 60)
    return s


def _llm(settings: Settings) -> LLMClient:
    llm = LLMClient(settings)
    llm._active_store = type("NoPolicy", (), {"get": staticmethod(lambda _r: None)})()
    return llm


# -- defaults ----------------------------------------------------------------


def test_shipped_config_offers_claude_but_defaults_to_open_models() -> None:
    settings = load_settings(env_file=None)  # never pull the developer's .env into tests
    assert settings.providers["claude"].kind == "claude_cli"
    assert settings.providers["claude"].api_key_env is None, "no key is ever configured"
    assert {r.provider for r in settings.roles.values()} == {"ollama"}


def test_existing_providers_default_to_openai_compatible() -> None:
    assert ProviderConfig(base_url="http://x/v1").kind == "openai_compatible"


# -- the call itself -----------------------------------------------------------


async def test_routes_a_role_to_the_cli_as_a_bare_completion(cli_log) -> None:
    llm = _llm(_settings())
    resp = await llm.complete(
        [
            ChatMessage(role="system", content="You are the coder."),
            ChatMessage(role="user", content="Add a DELETE endpoint."),
        ],
        role="coder",
    )
    assert resp.provider == "claude"
    assert resp.model == "claude-haiku-4-5-20251001"
    assert resp.content == "reply to: Add a DELETE endpoint."
    # input + cache creation + cache read; output separately.
    assert (resp.usage.prompt_tokens, resp.usage.completion_tokens) == (115, 7)

    (call,) = _calls(cli_log)
    argv = call["argv"]
    assert argv[argv.index("--model") + 1] == "claude-haiku-4-5-20251001"
    assert argv[argv.index("--tools") + 1] == "", "the CLI must have no tools"
    for flag in ("-p", "--safe-mode", "--no-session-persistence", "--disable-slash-commands"):
        assert flag in argv
    assert call["system"] == "You are the coder."
    assert call["prompt"] == "Add a DELETE endpoint."
    assert Path(call["cwd"]).resolve() != Path.cwd().resolve(), "no project may be in view"


def test_render_prompt_collects_every_system_message_and_renders_turns() -> None:
    system, prompt = render_prompt(
        [
            {"role": "system", "content": "persona"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answer"},
            {"role": "user", "content": "second"},
            {"role": "system", "content": "reply as JSON"},  # complete_structured appends this
        ]
    )
    assert system == "persona\n\nreply as JSON"
    assert prompt.index("<user>\nfirst") < prompt.index("<assistant>\nanswer") < prompt.index("second")


async def test_other_roles_never_touch_the_cli(cli_log, monkeypatch) -> None:
    llm = _llm(_settings())
    assert llm._primary_provider("planner") == "ollama"
    assert not cli_log.exists()


# -- one run, one token --------------------------------------------------------


async def test_token_reaches_only_the_run_it_was_given_to(cli_log) -> None:
    llm = _llm(_settings())

    async def run(token: str | None, label: str) -> None:
        bind_run_token(RunToken(token))
        await llm.complete([ChatMessage(role="user", content=label)], role="coder")

    await asyncio.gather(
        asyncio.create_task(run("tok-run-A-12345678", "A")),
        asyncio.create_task(run("tok-run-B-87654321", "B")),
        asyncio.create_task(run(None, "C")),
    )
    await llm.complete([ChatMessage(role="user", content="D")], role="coder")  # outside any run

    seen = {c["prompt"]: c["token"] for c in _calls(cli_log)}
    assert seen == {"A": "tok-run-A-12345678", "B": "tok-run-B-87654321", "C": None, "D": None}
    assert current_token() is None, "nothing leaks into the surrounding context"


def test_paid_api_keys_and_host_session_never_reach_the_cli() -> None:
    env = subprocess_env(
        "tok",
        base={
            "PATH": "x",
            "ANTHROPIC_API_KEY": "sk-paid",
            "ANTHROPIC_AUTH_TOKEN": "paid",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_SESSION_ID": "s",
            "CLAUDE_CODE_OAUTH_TOKEN": "someone-elses",
        },
    )
    assert env == {"PATH": "x", "CLAUDE_CODE_OAUTH_TOKEN": "tok"}
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in subprocess_env(None, base={"CLAUDE_CODE_OAUTH_TOKEN": "x"})


async def test_cli_sees_no_paid_key_even_when_the_host_has_one(cli_log, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-never-be-used")
    llm = _llm(_settings())
    await llm.complete([ChatMessage(role="user", content="x")], role="coder")
    (call,) = _calls(cli_log)
    assert call["anthropic_api_key"] is False
    assert call["anthropic_auth_token"] is False


def test_run_token_never_shows_its_value() -> None:
    holder = RunToken("  tok-secret-value  ")
    assert holder.reveal() == "tok-secret-value"
    assert "tok-secret" not in repr(holder)
    holder.clear()
    assert holder.reveal() is None


async def test_orchestrator_binds_the_token_to_the_run_task_and_drops_it(monkeypatch) -> None:
    from sia.core.orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    orch._tasks, orch._run_tokens, orch._decisions = {}, {}, {}
    seen: list[str | None] = []

    async def fake_execute(*_a, **_k):
        seen.append(current_token())

    monkeypatch.setattr(orch, "execute", fake_execute, raising=False)
    run_id = orch.start("goal", claude_token="tok-for-this-run-only")
    holder = orch._run_tokens[run_id]
    await orch._tasks[run_id]
    await asyncio.sleep(0)  # let the done-callback run

    assert seen == ["tok-for-this-run-only"]
    assert run_id not in orch._run_tokens
    assert holder.reveal() is None, "released when the run ends"
    assert current_token() is None, "the server's own context never held it"


def test_decide_rearms_a_parked_run_only_with_a_fresh_token() -> None:
    from sia.core.orchestrator import Orchestrator

    orch = Orchestrator.__new__(Orchestrator)
    loop = asyncio.new_event_loop()
    try:
        holder = RunToken(None)  # cleared when the run parked at the gate
        orch._run_tokens = {"r1": holder}
        orch._decisions = {"r1": loop.create_future()}
        assert orch.decide("r1", "improve", "fix it", claude_token="tok-fresh-123456")
        assert holder.reveal() == "tok-fresh-123456"
    finally:
        loop.close()


# -- failures -------------------------------------------------------------------


async def test_not_logged_in_is_an_authentication_failure_and_not_retried(cli_log, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "not-logged-in")
    llm = _llm(_settings(retries=3))
    with pytest.raises(LLMError, match=ErrorClass.AUTHENTICATION):
        await llm.complete([ChatMessage(role="user", content="x")], role="coder")
    assert len(_calls(cli_log)) == 1


async def test_a_rejected_token_is_masked_in_the_error(cli_log, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "bad-token")
    bind_run_token(RunToken("tok-must-not-leak-9876"))
    cli = ClaudeCliClient(FAKE)
    with pytest.raises(ClaudeCliError) as err:
        await cli.chat.completions.create(model="m", messages=[{"role": "user", "content": "x"}])
    assert err.value.error_class == ErrorClass.AUTHENTICATION
    assert "tok-must-not-leak" not in str(err.value)
    assert "***" in str(err.value)


async def test_a_crashed_cli_is_retryable_provider_trouble(cli_log, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "garbage")
    with pytest.raises(ClaudeCliError) as err:
        await ClaudeCliClient(FAKE).chat.completions.create(
            model="m", messages=[{"role": "user", "content": "x"}]
        )
    assert err.value.error_class == ErrorClass.PROVIDER_INTERNAL
    assert "boom" in str(err.value)


async def test_a_hung_cli_times_out_and_is_killed(cli_log, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "sleep")
    with pytest.raises(ClaudeCliError) as err:
        await ClaudeCliClient(FAKE).chat.completions.create(
            model="m", messages=[{"role": "user", "content": "x"}], timeout=2
        )
    assert err.value.error_class == ErrorClass.TIMEOUT


async def test_missing_cli_is_reported_plainly() -> None:
    with pytest.raises(ClaudeCliError, match="not found"):
        await ClaudeCliClient("definitely-not-a-claude-binary").chat.completions.create(
            model="m", messages=[{"role": "user", "content": "x"}]
        )


# -- probe and API ----------------------------------------------------------------


async def test_probe_lists_models_and_reports_login_as_information(cli_log) -> None:
    from sia.llm.probe import cost_hint, probe_provider

    result = await probe_provider(_settings(), "claude")
    assert result.status == "ok", "no CLI login is normal - a run brings its own token"
    assert result.models[0] == "claude-haiku-4-5-20251001", "cheapest first"
    assert "each run asks" in result.detail
    assert cost_hint("claude", result.models[0], "claude_cli") == "subscription"


async def test_api_asks_for_a_login_before_starting_a_claude_run(cli_log, monkeypatch) -> None:
    from fastapi import HTTPException
    from server import main

    settings = _settings()
    monkeypatch.setattr(main.app.state, "settings", settings, raising=False)
    monkeypatch.setattr(
        main.app.state, "orchestrator", type("O", (), {"_llm": _llm(settings)})(), raising=False
    )
    with pytest.raises(HTTPException) as err:
        await main._require_claude_login(None)
    assert err.value.status_code == 428
    assert str(err.value.detail).startswith("claude_login_required")

    await main._require_claude_login("tok-given-with-the-run")  # a token satisfies it
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "cli-logged-in")
    await main._require_claude_login(None)  # so does the CLI's own normal login


async def test_api_asks_nothing_when_no_role_uses_claude(monkeypatch) -> None:
    from server import main

    settings = _settings()
    settings.roles.pop("coder")
    monkeypatch.setattr(main.app.state, "settings", settings, raising=False)
    monkeypatch.setattr(
        main.app.state, "orchestrator", type("O", (), {"_llm": _llm(settings)})(), raising=False
    )
    await main._require_claude_login(None)


async def test_api_refuses_to_store_a_claude_token(monkeypatch, tmp_path) -> None:
    from fastapi import HTTPException
    from server import main

    import sia.core.runtime_settings as rs

    path = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(rs, "_default_path", lambda: path)
    monkeypatch.setattr(main.app.state, "settings", _settings(), raising=False)
    with pytest.raises(HTTPException) as err:
        await main.upsert_runtime_provider(
            main.RuntimeProviderUpsertRequest(name="claude", base_url="", api_key="tok-x")
        )
    assert err.value.status_code == 422
    assert not path.exists(), "nothing written to disk"


def test_request_models_keep_the_token_out_of_reprs() -> None:
    from server.main import CreateRunRequest, DecisionRequest

    run = CreateRunRequest(goal="g", claude_token="tok-hidden-12345")
    decision = DecisionRequest(action="improve", feedback="f", claude_token="tok-hidden-12345")
    for model in (run, decision):
        assert isinstance(model.claude_token, SecretStr)
        assert "tok-hidden" not in repr(model)
        assert "tok-hidden" not in str(model.model_dump())


@pytest.mark.parametrize("action", ["approve", "reject", "improve"])
async def test_gate_decisions_that_call_the_model_ask_for_a_login(cli_log, monkeypatch, action) -> None:
    """approve/reject run the learning step (a model call) and improve runs a
    round. The token was dropped at the gate, so each must ask again - without
    this the skill proposal would fail silently, being best-effort."""
    from fastapi import HTTPException
    from server import main

    settings = _settings()
    settings.roles["default"] = RoleModel(provider="claude", model="claude-haiku-4-5-20251001")
    orch = type("O", (), {"_llm": _llm(settings), "decide": lambda *a, **k: True})()
    monkeypatch.setattr(main.app.state, "settings", settings, raising=False)
    monkeypatch.setattr(main.app.state, "orchestrator", orch, raising=False)

    with pytest.raises(HTTPException) as err:
        await main.decide_run("r1", main.DecisionRequest(action=action, feedback="f"))
    assert err.value.status_code == 428
    ok = await main.decide_run(
        "r1", main.DecisionRequest(action=action, feedback="f", claude_token="tok-123456789")
    )
    assert ok == {"ok": True}
