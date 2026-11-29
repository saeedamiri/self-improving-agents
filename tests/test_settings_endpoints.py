"""WP-05: the real /api/settings/* endpoint functions, called directly (no
TestClient, no DB) - server/main.py's module-level code needs no live
Postgres to import (only the lifespan async context manager touches the
DB, and that only runs on ASGI startup), and these specific handlers don't
touch app.state at all. Confirmed by importing server.main with the dev
DB stopped during development of this test."""

from __future__ import annotations

from server.main import (
    RuntimeProviderUpsertRequest,
    RuntimeRoleUpsertRequest,
    list_runtime_providers,
    list_runtime_roles,
    upsert_runtime_provider,
    upsert_runtime_role,
)

import sia.core.runtime_settings as runtime_settings_module


def _use_tmp_store(monkeypatch, tmp_path):
    path = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(runtime_settings_module, "_default_path", lambda: path)
    return path


async def test_list_providers_empty(monkeypatch, tmp_path):
    _use_tmp_store(monkeypatch, tmp_path)
    result = await list_runtime_providers()
    assert result["providers"] == {}


async def test_upsert_provider_masks_key_in_response(monkeypatch, tmp_path):
    """The whole point: a full key must never come back from this endpoint,
    not even on the same request that just set it."""
    _use_tmp_store(monkeypatch, tmp_path)
    req = RuntimeProviderUpsertRequest(
        name="myopenai", base_url="https://api.openai.com/v1", api_key="sk-verysecretkey12345"
    )
    result = await upsert_runtime_provider(req)
    assert result["ok"] is True
    assert result["api_key_masked"] == "sk-v***"
    assert "sk-verysecretkey12345" not in str(result)


async def test_list_providers_after_upsert_also_masks(monkeypatch, tmp_path):
    _use_tmp_store(monkeypatch, tmp_path)
    await upsert_runtime_provider(
        RuntimeProviderUpsertRequest(name="p", base_url="https://x", api_key="sk-abcdefgh")
    )
    result = await list_runtime_providers()
    assert result["providers"]["p"]["api_key_masked"] == "sk-a***"
    assert "sk-abcdefgh" not in str(result)


async def test_upsert_role_roundtrip(monkeypatch, tmp_path):
    _use_tmp_store(monkeypatch, tmp_path)
    req = RuntimeRoleUpsertRequest(name="planner", provider="myopenai", model="gpt-4o-mini")
    result = await upsert_runtime_role(req)
    assert result == {"ok": True, "name": "planner", "provider": "myopenai", "model": "gpt-4o-mini"}

    listed = await list_runtime_roles()
    assert listed == {"roles": {"planner": {"provider": "myopenai", "model": "gpt-4o-mini"}}}


async def test_upsert_provider_without_key_is_masked_none(monkeypatch, tmp_path):
    """A base_url-only provider entry (e.g. Ollama, which needs no key) must
    not error and must report no key rather than a masked empty string."""
    _use_tmp_store(monkeypatch, tmp_path)
    req = RuntimeProviderUpsertRequest(name="local", base_url="http://localhost:11434/v1")
    result = await upsert_runtime_provider(req)
    assert result["api_key_masked"] is None
