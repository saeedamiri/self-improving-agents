"""Connectors: the bridge between simulated worlds and real systems (§11).

Contract parity (plan test requirement): SimulatedSupportConnector and
HttpJsonConnector implement the SAME SupportConnector contract, so a policy
validated against the simulated adapter transfers to the real one.

Modes:
- simulated : in-memory world, existing internal gating
- staged    : real HTTP against a STAGING base_url; reads allowed, mutations
              additionally require a SIGNED human approval token AND the
              explicit env flag SIA_ENABLE_STAGED_MUTATION=1
- live      : like staged against production hosts (still approval-gated)

Every outbound call passes an EgressGuard (host/method/data-class/rate).
Every mutation executes through the ExternalActionLedger with idempotency.

Canary + rollback: registering a connector snapshots the previous config;
`canary()` probes the new one and, on failure, restores the complete prior
configuration bundle from the snapshot (exit gate).
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from sia.core.action_control import EgressGuard, NetworkScope
from sia.core.action_ledger import ExternalActionLedger
from sia.core.approval_signing import (
    ActionSigner,
    artifact_digest,
)
from sia.plugins.support import SupportWorld


class StagedMutationBlocked(PermissionError):
    pass


class ConnectorError(RuntimeError):
    pass


@dataclass
class ConnectorConfig:
    name: str
    mode: str = "simulated"          # simulated | staged | live
    base_url: str = ""
    staging_base_url: str = ""
    network_scope: dict = field(default_factory=lambda: {
        "allowed_hosts": [], "allowed_methods": ["GET"],
        "max_calls_per_minute": 30,
        "data_classes_allowed": ["public", "operational"],
    })

    def effective_base(self) -> str:
        if self.mode == "staged" and self.staging_base_url:
            return self.staging_base_url
        return self.base_url

    def to_dict(self) -> dict:
        return {
            "name": self.name, "mode": self.mode,
            "base_url": self.base_url,
            "staging_base_url": self.staging_base_url,
            "network_scope": self.network_scope,
        }


class SupportConnector:
    """The contract both adapters implement (parity surface)."""

    async def fetch_tickets(self) -> list[dict]:
        raise NotImplementedError

    async def get_order(self, order_id: str) -> dict:
        raise NotImplementedError

    async def post_note(self, ticket_id: str, body: str) -> dict:
        raise NotImplementedError


class SimulatedSupportConnector(SupportConnector):
    """Adapter over the in-memory world - the parity baseline."""

    def __init__(self, world: SupportWorld) -> None:
        self.world = world

    async def fetch_tickets(self) -> list[dict]:
        return [
            {"id": t.id, "state": t.state, "subject": t.subject}
            for t in self.world.tickets.values()
        ]

    async def get_order(self, order_id: str) -> dict:
        order = self.world.orders.get(order_id)
        if order is None:
            raise ConnectorError(f"unknown order '{order_id}'")
        return order

    async def post_note(self, ticket_id: str, body: str) -> dict:
        t = self.world.tickets.get(ticket_id)
        if t is None:
            raise ConnectorError(f"unknown ticket '{ticket_id}'")
        t.notes.append(body)
        return {"ok": True}


class HttpJsonConnector(SupportConnector):
    """Real HTTP adapter with deterministic JSON conventions:

        GET  {base}/tickets           -> [{"id", "state", "subject"}, ...]
        GET  {base}/orders/{id}       -> order object
        POST {base}/tickets/{id}/notes {"body": ...} -> {"ok": true}
    """

    def __init__(self, guard: EgressGuard, base_url: str,
                 headers: dict[str, str] | None = None) -> None:
        self.guard = guard
        self.base_url = base_url.rstrip("/")
        self.headers = headers or {}

    def _request(self, method: str, path: str, body: dict | None = None,
                 data_class: str = "operational") -> Any:
        url = f"{self.base_url}{path}"
        self.guard.check(url, method, data_class=data_class)
        req = urllib.request.Request(url, method=method, headers={
            **self.headers,
            **({"Content-Type": "application/json"} if body is not None else {}),
        })
        data = json.dumps(body).encode() if body is not None else None
        with urllib.request.urlopen(req, data=data, timeout=30) as resp:
            payload = resp.read().decode()
        return json.loads(payload) if payload.strip() else {}

    async def fetch_tickets(self) -> list[dict]:
        return await asyncio.to_thread(self._request, "GET", "/tickets")

    async def get_order(self, order_id: str) -> dict:
        return await asyncio.to_thread(
            self._request, "GET", f"/orders/{order_id}")

    async def post_note(self, ticket_id: str, body: str) -> dict:
        return await asyncio.to_thread(
            self._request, "POST", f"/tickets/{ticket_id}/notes",
            body={"body": body}, data_class="operational",
        )


def _mutation_allowed(mode: str) -> None:
    """Plan rule: mutating actions stay gated until a human explicitly
    enables staged mutation for this deployment."""
    if mode == "simulated":
        return  # internal world gating applies instead
    if os.environ.get("SIA_ENABLE_STAGED_MUTATION") != "1":
        raise StagedMutationBlocked(
            "external mutations are disabled: set SIA_ENABLE_STAGED_MUTATION=1 "
            "after the connector contract passes staging review")


class ExternalActionBridge:
    """Executes connector MUTATIONS under the full §11 control stack:
    egress check -> signed human approval (artifact-bound) -> ledger
    idempotency -> compensation hook."""

    def __init__(self, *, ledger: ExternalActionLedger, signer: ActionSigner,
                 org_id: str) -> None:
        self.ledger = ledger
        self.signer = signer
        self.org_id = org_id

    async def mutate(
        self,
        *,
        connector_mode: str,
        call: Callable[[], Awaitable[dict]],
        subject: str,
        content: str,
        approval_token: str,
        kind: str = "connector.post_note",
        actor: str = "support-agent",
        idempotency_key: str,
        metadata: dict | None = None,
    ) -> dict:
        digest = artifact_digest(content)
        # Idempotency authority is the LEDGER: a recorded success replays
        # without re-verifying the (single-use) signature and never re-hits
        # the connector.
        prior = self.ledger.succeeded_result(idempotency_key)
        if prior is None:
            _mutation_allowed(connector_mode)
            # Verify BEFORE any I/O; raises Forged/Expired/Replayed on
            # violation. The approval must bind the exact artifact content.
            payload = self.signer.verify(
                approval_token, expected_kind="external_action",
                expected_subject=subject, artifact_digest=digest,
            )
            action_id = payload["action_id"]
        else:
            action_id = prior.get("approval_action_id", "")
        return await self.ledger.execute(
            idempotency_key=idempotency_key,
            fn=call,
            kind=kind,
            org_id=self.org_id,
            subject=subject,
            actor=actor,
            approval_action_id=action_id,
            artifact_digest=digest,
            metadata=metadata or {},
        )


# ---------------------------------------------------------------------------
# Registry with canary + complete rollback
# ---------------------------------------------------------------------------

CONNECTORS_DIR = Path("config/connectors")


class ConnectorManager:
    def __init__(self, *, ledger: ExternalActionLedger,
                 signer: ActionSigner, orgs_dir: Path | None = None) -> None:
        CONNECTORS_DIR.mkdir(parents=True, exist_ok=True)
        self.ledger = ledger
        self.signer = signer
        self.connectors: dict[str, ConnectorConfig] = {}
        self._snapshots: dict[str, dict] = {}

    def _path(self, org_name: str) -> Path:
        return CONNECTORS_DIR / f"{org_name}.yaml"

    def register(self, org_name: str, cfg: ConnectorConfig) -> dict:
        """Register/replace a connector; snapshots the prior bundle so a
        failed canary can restore it completely."""
        path = self._path(org_name)
        if path.exists():
            try:
                self._snapshots[org_name] = yaml.safe_load(
                    path.read_text(encoding="utf-8-sig")) or {}
            except Exception:  # noqa: BLE001
                self._snapshots[org_name] = {}
        self.connectors[org_name] = cfg
        path.write_text(
            yaml.safe_dump({"connectors": [cfg.to_dict()]},
                           sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        return {"registered": cfg.name, "mode": cfg.mode,
                "snapshot_available": org_name in self._snapshots}

    def load(self, org_name: str) -> dict:
        path = self._path(org_name)
        if not path.exists():
            return {"connectors": []}
        return yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}

    def restore_snapshot(self, org_name: str) -> bool:
        snap = self._snapshots.get(org_name)
        if snap is None:
            return False
        path = self._path(org_name)
        path.write_text(yaml.safe_dump(snap, sort_keys=False), encoding="utf-8")
        restored = (snap.get("connectors") or [{}])[0]
        self.connectors.pop(org_name, None)
        if restored:
            try:
                self.connectors[org_name] = ConnectorConfig(**restored)
            except TypeError:
                pass
        return True

    async def canary(self, org_name: str, probe: Callable[[ConnectorConfig], Awaitable[None]]) -> dict:
        """Run `probe` against the newest registered connector; any exception
        rolls the COMPLETE configuration back to the pre-registration snapshot."""
        cfg = self.connectors.get(org_name)
        if cfg is None:
            raise ConnectorError(f"no connector registered for '{org_name}'")
        try:
            await probe(cfg)
        except Exception as err:  # noqa: BLE001 - any canary failure rolls back
            rolled = self.restore_snapshot(org_name)
            return {
                "canary": "failed", "rolled_back": rolled,
                "error": f"{type(err).__name__}: {err}",
                "active_config": (self.load(org_name)),
            }
        return {"canary": "passed", "mode": cfg.mode,
                "base": cfg.effective_base() or "(in-memory)"}


def build_connector(cfg: ConnectorConfig, world: SupportWorld | None) -> SupportConnector:
    if cfg.mode == "simulated":
        if world is None:
            raise ConnectorError("simulated connector needs a world")
        return SimulatedSupportConnector(world)
    scope = NetworkScope(**(cfg.network_scope or {}))
    return HttpJsonConnector(EgressGuard(scope), cfg.effective_base())
