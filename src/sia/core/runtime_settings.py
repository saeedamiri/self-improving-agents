"""Runtime-configurable provider keys and role routes (WP-05).

File-backed (config/runtime_settings.json), mirroring ActivePolicyStore's
pattern (core/tuning/registries.py) - a deliberate deviation from the
original work-package doc's "Postgres runtime_settings table" wording.
LLMClient is instantiated synchronously from ~8 call sites across the
codebase; threading an async Postgres Store into all of them (or making
routing methods async) would be a much larger, riskier change to a
well-tested, audited core module than the actual goal (an operator can
change a key without SSH/restart) requires. Single-file, single-operator
scope matches this doc's own explicit scope limit - full multi-tenant
settings management stays out of scope until WP-12.

Persistence note: like config/models/active.json, this file lives on disk
and is ephemeral on a hosting platform without a persisted volume - bind-
mount config/ (or this file specifically) in production the same way
docker-compose.yml already bind-mounts runs/ and skills/.
"""

from __future__ import annotations

import json
from pathlib import Path


def _default_path() -> Path:
    return Path("config") / "runtime_settings.json"


def mask_key(key: str | None) -> str | None:
    """First 4 chars visible, rest masked with a fixed-length marker (does
    not leak the real key length) - never return a full key over the API."""
    if not key:
        return None
    if len(key) <= 4:
        return "*" * len(key)
    return key[:4] + "***"


class RuntimeSettingsStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict:
        if not self.path.exists():
            return {"providers": {}, "roles": {}}
        data = json.loads(self.path.read_text(encoding="utf-8-sig")) or {}
        data.setdefault("providers", {})
        data.setdefault("roles", {})
        from sia.core.redaction import register_runtime_secret

        for entry in data["providers"].values():
            if isinstance(entry, dict) and entry.get("api_key"):
                register_runtime_secret(str(entry["api_key"]))
        return data

    def _write(self, data: dict) -> None:
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    # -- providers --------------------------------------------------------

    def get_provider(self, name: str) -> dict | None:
        return self._read()["providers"].get(name)

    def list_providers(self) -> dict[str, dict]:
        return self._read()["providers"]

    def put_provider(self, name: str, *, base_url: str, api_key: str | None) -> dict:
        data = self._read()
        entry = {"base_url": base_url, "api_key": api_key}
        data["providers"][name] = entry
        self._write(data)
        if api_key:
            from sia.core.redaction import register_runtime_secret

            register_runtime_secret(api_key)
        return entry

    def delete_provider(self, name: str) -> bool:
        data = self._read()
        if name not in data["providers"]:
            return False
        del data["providers"][name]
        self._write(data)
        return True

    # -- roles --------------------------------------------------------------

    def get_role(self, name: str) -> dict | None:
        return self._read()["roles"].get(name)

    def list_roles(self) -> dict[str, dict]:
        return self._read()["roles"]

    def put_role(self, name: str, *, provider: str, model: str) -> dict:
        data = self._read()
        entry = {"provider": provider, "model": model}
        data["roles"][name] = entry
        self._write(data)
        return entry

    def delete_role(self, name: str) -> bool:
        data = self._read()
        if name not in data["roles"]:
            return False
        del data["roles"][name]
        self._write(data)
        return True
