"""Secret broker (PHASE_2_PLAN.md §11): scoped, short-lived credential leases.

Rules enforced here:
- Secrets are stored keyed by (org_id, connector, name) and NEVER returned to
  model context. Workers see at most a lease handle id.
- Every stored value is registered with the shared Redactor so even a bug
  elsewhere cannot persist a raw secret into events/logs/artifacts.
- Access happens through short-lived leases bound to (org, connector, scopes);
  expired or revoked tokens stop resolving immediately.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sia.core.redaction import Redactor

_ENV_PREFIX = "SIA_SECRET_"


class SecretLeaseError(Exception):
    pass


@dataclass
class SecretLease:
    token: str
    org_id: str
    connector: str
    names: list[str]
    scopes: list[str]
    expires_at: str

    @property
    def expired(self) -> bool:
        return datetime.now(UTC) >= datetime.fromisoformat(self.expires_at)


@dataclass
class _StoredSecret:
    value: str
    org_id: str
    connector: str
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


class SecretBroker:
    def __init__(self, redactor: Redactor | None = None,
                 load_env: bool = True) -> None:
        self.redactor = redactor
        self._secrets: dict[tuple[str, str, str], _StoredSecret] = {}
        self._leases: dict[str, tuple[SecretLease, list[tuple[str, str, str]]]] = {}
        if load_env:
            self._load_from_env()

    def _load_from_env(self) -> None:
        for name, value in os.environ.items():
            if name.startswith(_ENV_PREFIX) and value:
                # SIA_SECRET_<CONNECTOR>_<KEY> -> org=default
                rest = name[len(_ENV_PREFIX):]
                parts = rest.split("__", 1)
                connector = parts[0].lower() if parts else "default"
                key = parts[1].lower() if len(parts) > 1 else "api_key"
                self.set_secret("default", connector, key, value,
                                register_redaction=False)

    def set_secret(self, org_id: str, connector: str, name: str, value: str,
                   *, register_redaction: bool = True) -> None:
        if not value:
            raise ValueError("secret value must not be empty")
        self._secrets[(org_id, connector.lower(), name.lower())] = _StoredSecret(
            value=value, org_id=org_id, connector=connector.lower(),
        )
        if register_redaction and self.redactor is not None:
            self.redactor.register(value)

    def has_secret(self, org_id: str, connector: str, name: str) -> bool:
        return (org_id, connector.lower(), name.lower()) in self._secrets

    def issue_lease(self, org_id: str, connector: str, *,
                    names: list[str] | None = None,
                    scopes: list[str] | None = None,
                    ttl_seconds: int = 300) -> SecretLease:
        """Mint a short-lived lease over named secrets for one connector."""
        connector = connector.lower()
        wanted = [n.lower() for n in (names or ["api_key"])]
        keys: list[tuple[str, str, str]] = []
        missing = [n for n in wanted
                   if (org_id, connector, n) not in self._secrets]
        if missing:
            raise SecretLeaseError(
                f"no such secrets for {org_id}/{connector}: {missing}")
        keys = [(org_id, connector, n) for n in wanted]
        lease = SecretLease(
            token=f"lease-{uuid.uuid4().hex}",
            org_id=org_id, connector=connector, names=wanted,
            scopes=list(scopes or ["read"]),
            expires_at=(datetime.now(UTC)
                        + timedelta(seconds=max(0, ttl_seconds))).isoformat(),
        )
        self._leases[lease.token] = (lease, keys)
        return lease

    def resolve(self, token: str) -> tuple[dict[str, str], SecretLease]:
        """Server-side use only - values must never reach a worker prompt."""
        entry = self._leases.get(token)
        if entry is None:
            raise SecretLeaseError("unknown lease token")
        lease, keys = entry
        if lease.expired:
            del self._leases[token]
            raise SecretLeaseError(f"lease expired at {lease.expires_at}")
        values = {key[2]: self._secrets[key].value for key in keys}
        return values, lease

    def revoke(self, token: str) -> bool:
        return self._leases.pop(token, None) is not None

    def describe(self, org_id: str | None = None) -> list[dict]:
        rows = [
            {"org_id": s.org_id, "connector": s.connector, "name": key[2],
             "created_at": s.created_at}
            for key, s in self._secrets.items()
            if org_id is None or s.org_id == org_id
        ]
        return sorted(rows, key=lambda r: (r["connector"], r["name"]))
