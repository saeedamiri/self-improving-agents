"""WP-05: RuntimeSettingsStore (config/runtime_settings.json) - the
file-backed store LLMClient and the /api/settings/* endpoints both read
from. Fully offline, no DB."""

from __future__ import annotations

from sia.core.runtime_settings import RuntimeSettingsStore, mask_key


def test_mask_key_short():
    assert mask_key(None) is None
    assert mask_key("") is None
    assert mask_key("ab") == "**"


def test_mask_key_normal():
    assert mask_key("sk-abcdef1234567890") == "sk-a***"


def test_mask_key_does_not_leak_length():
    # a fixed-length marker regardless of the real key's length
    short = mask_key("sk-abXYZ")
    long_ = mask_key("sk-abcdefghijklmnopqrstuvwxyz0123456789")
    assert short == long_ == "sk-a***"


def test_empty_store_returns_empty(tmp_path):
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    assert store.list_providers() == {}
    assert store.list_roles() == {}
    assert store.get_provider("zen") is None
    assert store.get_role("planner") is None


def test_put_and_get_provider_roundtrip(tmp_path):
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    store.put_provider("myopenai", base_url="https://api.openai.com/v1", api_key="sk-real-key")
    entry = store.get_provider("myopenai")
    assert entry == {"base_url": "https://api.openai.com/v1", "api_key": "sk-real-key"}
    assert store.list_providers() == {"myopenai": entry}


def test_put_and_get_role_roundtrip(tmp_path):
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    store.put_role("planner", provider="myopenai", model="gpt-4o-mini")
    assert store.get_role("planner") == {"provider": "myopenai", "model": "gpt-4o-mini"}


def test_upsert_overwrites(tmp_path):
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    store.put_provider("p", base_url="https://a", api_key="key1")
    store.put_provider("p", base_url="https://b", api_key="key2")
    assert store.get_provider("p") == {"base_url": "https://b", "api_key": "key2"}


def test_delete_provider(tmp_path):
    store = RuntimeSettingsStore(tmp_path / "runtime_settings.json")
    store.put_provider("p", base_url="https://a", api_key="k")
    assert store.delete_provider("p") is True
    assert store.get_provider("p") is None
    assert store.delete_provider("p") is False  # already gone


def test_persists_across_instances(tmp_path):
    """A fresh RuntimeSettingsStore instance (e.g. a new request) sees what
    a prior instance wrote - this is the whole point: no in-process cache
    that would require a restart to pick up a change."""
    path = tmp_path / "runtime_settings.json"
    RuntimeSettingsStore(path).put_provider("p", base_url="https://a", api_key="k")
    reloaded = RuntimeSettingsStore(path)
    assert reloaded.get_provider("p") == {"base_url": "https://a", "api_key": "k"}


def test_default_path_is_config_dir():
    store = RuntimeSettingsStore()
    assert store.path.parent.name == "config"
    assert store.path.name == "runtime_settings.json"
