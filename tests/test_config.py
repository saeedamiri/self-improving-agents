from pathlib import Path

import pytest

from sia.config import load_settings


def _write_cfg(tmp_path: Path, text: str) -> Path:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(text, encoding="utf-8")
    return cfg


def test_load_defaults(tmp_path):
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  zen: {base_url: https://opencode.ai/zen/v1, api_key_env: OPENCODE_API_KEY}
roles:
  default: {provider: zen, model: big-pickle}
""",
    )
    settings = load_settings(cfg, env_file=None)
    assert settings.sandbox.mode == "docker"
    assert settings.limits.max_fix_iterations == 3
    assert settings.role("planner").model == "big-pickle"  # falls back to default
    assert settings.resolve_api_key("zen") is None  # env not set


def test_env_interpolation(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_BASE_URL", "http://example.internal/v1")
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  custom: {base_url: "${MY_BASE_URL}"}
roles:
  default: {provider: custom, model: m1}
""",
    )
    settings = load_settings(cfg, env_file=None)
    assert settings.providers["custom"].base_url == "http://example.internal/v1"


def test_missing_env_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("DEFINITELY_NOT_SET_XYZ", raising=False)
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  x: {base_url: "${DEFINITELY_NOT_SET_XYZ}"}
roles:
  default: {provider: x, model: m}
""",
    )
    with pytest.raises(ValueError, match="DEFINITELY_NOT_SET_XYZ"):
        load_settings(cfg, env_file=None)


def test_sandbox_mode_env_override(tmp_path, monkeypatch):
    """Deployment override (DEPLOYMENT_READINESS_PLAN §3.1): containers have
    no Docker daemon, so SIA_SANDBOX_MODE=local must win over the YAML."""
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  zen: {base_url: https://opencode.ai/zen/v1}
roles:
  default: {provider: zen, model: big-pickle}
sandbox:
  mode: docker
""",
    )
    monkeypatch.setenv("SIA_SANDBOX_MODE", "local")
    settings = load_settings(cfg, env_file=None)
    assert settings.sandbox.mode == "local"


def test_sandbox_mode_env_override_invalid_rejected(tmp_path, monkeypatch):
    cfg = _write_cfg(tmp_path, "providers: {}\nroles: {}\n")
    monkeypatch.setenv("SIA_SANDBOX_MODE", "kubernetes")
    with pytest.raises(ValueError, match="sandbox"):
        load_settings(cfg, env_file=None)


def _fast_roles_cfg(tmp_path: Path) -> Path:
    return _write_cfg(
        tmp_path,
        """
providers:
  zen: {base_url: https://opencode.ai/zen/v1, api_key_env: OPENCODE_API_KEY}
  openai: {base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY}
roles:
  default: {provider: zen, model: free-model}
  planner: {provider: zen, model: free-model}
  verifier: {provider: zen, model: free-model}
  coder: {provider: zen, model: free-model}
fast_roles:
  enabled_when_env: OPENAI_API_KEY
  provider: openai
  model: gpt-4o-mini
  roles: [planner, verifier]
""",
    )


def test_fast_roles_block_is_refused(tmp_path, monkeypatch):
    """WP-03's fast-path was removed by WP-19.

    It switched Planner and Verifier onto a paid model whenever a named env var
    happened to be present - for any reason, with no operator signal and no
    choice. A leftover block is now refused loudly rather than ignored, because
    silently dropping it would leave an operator believing routing they
    configured is still in force.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    with pytest.raises(ValueError, match="fast_roles"):
        load_settings(_fast_roles_cfg(tmp_path), env_file=None)


def test_env_key_alone_never_changes_routing(tmp_path, monkeypatch):
    """The invariant WP-19 exists to protect."""
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  zen: {base_url: https://opencode.ai/zen/v1, api_key_env: OPENCODE_API_KEY}
  openai: {base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY}
roles:
  default: {provider: zen, model: free-model}
  planner: {provider: zen, model: free-model}
""",
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    without = load_settings(cfg, env_file=None).role("planner")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    with_key = load_settings(cfg, env_file=None).role("planner")
    assert (without.provider, without.model) == (with_key.provider, with_key.model)


def test_fast_roles_block_absent_is_fine(tmp_path, monkeypatch):
    """No fast_roles block at all (e.g. an older/custom settings.yaml) must
    not error - it's entirely optional."""
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-real")
    cfg = _write_cfg(
        tmp_path,
        """
providers:
  zen: {base_url: https://opencode.ai/zen/v1}
roles:
  default: {provider: zen, model: free-model}
""",
    )
    settings = load_settings(cfg, env_file=None)
    assert settings.role("default").provider == "zen"
