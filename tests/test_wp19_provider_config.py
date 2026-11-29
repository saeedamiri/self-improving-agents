"""WP-19 — provider/model configuration, and no accidental paid routing.

Three defects converged on one screen:

1. `config/settings.yaml` pointed every role at `x-preview-f-free` with a
   fallback to `hy3-free`. Neither exists among the 63 models Zen currently
   returns, so a fresh clone configured for Zen failed on its first call.
2. A `fast_roles` block switched Planner and Verifier to paid `gpt-4o-mini` the
   moment any `OPENAI_API_KEY` appeared - for any reason, with no operator
   signal.
3. Choosing a model meant editing YAML, because the runtime store from WP-05
   had only free-text boxes over it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sia.config import load_settings
from sia.llm.probe import ProbeResult, cost_hint

SETTINGS = Path("config/settings.yaml")


# -- no path to accidental spend -------------------------------------------------------


def test_no_env_var_can_select_a_model() -> None:
    """The whole point: routing changes only because someone chose it."""
    raw = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
    assert "fast_roles" not in raw, (
        "fast_roles is back - an env var can silently select a paid model again"
    )


def test_a_leftover_fast_roles_block_is_refused_not_ignored(tmp_path: Path) -> None:
    """Silently dropping it would leave an operator trusting dead routing."""
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        "providers:\n  ollama:\n    base_url: http://localhost:11434/v1\n"
        "roles:\n  default: { provider: ollama, model: m }\n"
        "fast_roles:\n  enabled_when_env: OPENAI_API_KEY\n"
        "  provider: openai\n  model: gpt-4o-mini\n  roles: [planner]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="fast_roles"):
        load_settings(cfg, env_file=None)


def test_shipped_defaults_are_local_and_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh clone with no keys at all must still be runnable, at no cost."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-change-nothing")
    settings = load_settings(SETTINGS, env_file=None)
    for role, spec in settings.roles.items():
        assert spec.provider == "ollama", f"{role} defaults to a non-local provider"
        assert cost_hint(spec.provider, spec.model) == "local"


def test_default_models_are_not_the_retired_zen_ones() -> None:
    text = SETTINGS.read_text(encoding="utf-8")
    for dead in ("x-preview-f-free", "hy3-free"):
        assert f"model: {dead}" not in text, f"{dead} no longer exists on Zen"


# -- cost hints are hints, not prices --------------------------------------------------


def test_cost_hint_never_claims_paid() -> None:
    """The models endpoint returns no pricing field. Unknown means unknown."""
    assert cost_hint("ollama", "qwen2.5-coder:7b") == "local"
    assert cost_hint("zen", "deepseek-v4-flash-free") == "free"
    assert cost_hint("zen", "nemotron-3-ultra-free") == "free"
    assert cost_hint("zen", "claude-opus-5") == "unknown"
    assert cost_hint("zen", "gpt-5.5") == "unknown"
    assert cost_hint("deepseek", "deepseek-chat") == "unknown"


def test_local_provider_models_are_free_whatever_they_are_called() -> None:
    assert cost_hint("ollama", "anything-at-all") == "local"


# -- discovery -------------------------------------------------------------------------


def test_probe_result_reports_reachability() -> None:
    ok = ProbeResult("zen", "ok", models=["a", "b"])
    assert ok.ok and len(ok.models) == 2
    for bad in ("auth-error", "bad-endpoint", "unreachable"):
        assert not ProbeResult("x", bad).ok


@pytest.mark.asyncio
async def test_discovery_endpoint_shapes_models_with_cost_hints(monkeypatch) -> None:
    """The endpoint must return ids AND hints, sorted, without leaking a key."""
    from server import main

    from sia.llm import probe as probe_mod

    async def fake_probe(_settings, name):
        return ProbeResult(name, "ok", models=["zeta", "alpha-free", "beta"])

    monkeypatch.setattr(probe_mod, "probe_provider", fake_probe)
    monkeypatch.setattr(main.app.state, "settings", object(), raising=False)

    result = await main.list_provider_models("zen")
    assert result["status"] == "ok"
    assert [m["id"] for m in result["models"]] == ["alpha-free", "beta", "zeta"]
    assert [m["cost"] for m in result["models"]] == ["free", "unknown", "unknown"]
    assert "api_key" not in str(result)


@pytest.mark.asyncio
async def test_unreachable_provider_is_reported_not_raised(monkeypatch) -> None:
    """A provider that cannot list models must degrade, never 500."""
    from server import main

    from sia.llm import probe as probe_mod

    async def fake_probe(_settings, name):
        return ProbeResult(name, "bad-endpoint", "404 no such route")

    monkeypatch.setattr(probe_mod, "probe_provider", fake_probe)
    monkeypatch.setattr(main.app.state, "settings", object(), raising=False)

    result = await main.list_provider_models("custom-gateway")
    assert result["status"] == "bad-endpoint"
    assert result["models"] == []
    assert "404" in result["detail"]
