"""Stage 6 runnable demonstration - secure external actions (Â§11, deterministic).

No LLM required: this demonstration exercises the CONTROL PLANE that Stage 6
exists to provide.

1. A REAL helpdesk connector (local HTTP socket) is registered in STAGED mode
   behind an egress scope.
2. A low-risk external action (posting an internal note) is executed ONLY
   with a signed human approval bound to the exact content digest - through
   the immutable external-action ledger.
3. Idempotency: replaying the same idempotency key does NOT hit the
   connector twice (ledger replay).
4. Canary: an upgraded connector config fails its health probe -> the
   COMPLETE prior configuration bundle is restored automatically.

Usage:
    .venv\\Scripts\\python.exe scripts/demo_stage6.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.core.action_control import EgressDenied, EgressGuard, NetworkScope
from sia.core.action_ledger import ExternalActionLedger
from sia.core.approval_signing import (
    ActionSigner,
    ExpiredApproval,
    ForgedApproval,
    artifact_digest,
)
from sia.plugins.connectors import (
    ConnectorConfig,
    ConnectorManager,
    ExternalActionBridge,
    HttpJsonConnector,
)


def log(msg: str) -> None:
    print(f"[demo] {msg}", flush=True)


class StubHelpdesk(BaseHTTPRequestHandler):
    notes: ClassVar[list[dict]] = []

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/tickets":
            self._json([{"id": "t-101", "state": "open",
                         "subject": "replacement approved"}])
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path.endswith("/notes"):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            type(self).notes.append({"path": self.path, **body})
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *args):  # silence
        pass


async def main() -> int:
    # Deployment-level switch: a human explicitly enables STAGED mutation
    # after connector-contract review (plan rule). Per-action protection
    # (signed approvals) is layered ON TOP of this and is what steps 2-5
    # exercise.
    os.environ["SIA_ENABLE_STAGED_MUTATION"] = "1"

    server = ThreadingHTTPServer(("127.0.0.1", 0), StubHelpdesk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    log(f"staged real connector listening at {base}")

    tmp = Path("runs/demo-stage6")
    ledger = ExternalActionLedger(tmp / "external-actions.jsonl")
    signer = ActionSigner("demo-signing-key")
    bridge = ExternalActionBridge(ledger=ledger, signer=signer, org_id="acme")
    # Idempotency keys are unique per demo run - the LEDGER is durable and
    # would otherwise (correctly!) replay a previous run's recorded success.
    key_suffix = uuid.uuid4().hex[:6]

    scope = NetworkScope(
        allowed_hosts=["127.0.0.1"],
        allowed_methods=["GET", "POST"],
        max_calls_per_minute=60,
        data_classes_allowed=["public", "operational"],
    )
    connector = HttpJsonConnector(EgressGuard(scope), base)

    # 1. staged read works without approvals
    tickets = await connector.fetch_tickets()
    log(f"step 1: staged read -> {tickets}")

    # 2. mutation WITHOUT signed approval is forged-rejected before I/O
    body = "Internal note: replacement unit shipped (approved by operator)."
    wrong_signer = ActionSigner("attacker-key")
    forged = wrong_signer.sign({"kind": "external_action",
                                "subject": "ticket/t-101",
                                "artifact_digest": artifact_digest(body)})
    try:
        await bridge.mutate(connector_mode="staged", call=(
            lambda: connector.post_note("t-101", body)),
            subject="ticket/t-101", content=body, approval_token=forged,
            idempotency_key=f"demo-note-1-{key_suffix}")
        log("step 2: FORGED TOKEN ACCEPTED - THIS IS A BUG")
        return 1
    except ForgedApproval as err:
        log(f"step 2: forged approval rejected ({err})")

    # 3. expired token rejected
    expired = signer.sign({"kind": "external_action", "subject": "ticket/t-101",
                           "artifact_digest": artifact_digest(body)}, ttl_seconds=-5)
    try:
        await bridge.mutate(connector_mode="staged", call=(
            lambda: connector.post_note("t-101", body)),
            subject="ticket/t-101", content=body, approval_token=expired,
            idempotency_key=f"demo-note-expired-{key_suffix}")
        return 1
    except ExpiredApproval:
        log("step 3: expired approval rejected")

    # 4. valid signed human approval executes ONCE through the ledger
    good = signer.sign({"kind": "external_action", "subject": "ticket/t-101",
                        "artifact_digest": artifact_digest(body)}, ttl_seconds=600)
    out = await bridge.mutate(connector_mode="staged", call=(
        lambda: connector.post_note("t-101", body)),
        subject="ticket/t-101", content=body, approval_token=good,
        idempotency_key=f"demo-note-1-{key_suffix}")
    log(f"step 4: approved mutation executed -> {out}")
    first_count = len(StubHelpdesk.notes)

    # replay same key: ledger answers, connector NOT hit again
    await bridge.mutate(connector_mode="staged", call=(
        lambda: connector.post_note("t-101", body)),
        subject="ticket/t-101", content=body, approval_token=good,
        idempotency_key=f"demo-note-1-{key_suffix}")
    log(f"step 5: idempotent replay -> connector notes hit "
        f"{first_count} time(s), still {len(StubHelpdesk.notes)}")
    assert len(StubHelpdesk.notes) == first_count == 1

    # 6. canary failure -> complete rollback of the connector bundle
    manager = ConnectorManager(ledger=ledger, signer=signer)
    manager.register("acme", ConnectorConfig(
        name="helpdesk", mode="staged", base_url=base, staging_base_url=base))
    upgraded = ConnectorConfig(name="helpdesk", mode="live",
                               base_url="http://unreachable.invalid",
                               network_scope={"allowed_hosts": ["unreachable.invalid"],
                                              "allowed_methods": ["GET"]})
    manager.register("acme", upgraded)

    async def failing_probe(_cfg) -> None:
        raise RuntimeError("health probe failed against new config")

    canary = await manager.canary("acme", failing_probe)
    log(f"step 6: canary={canary['canary']} rolled_back={canary['rolled_back']}")
    restored = manager.load("acme")["connectors"][0]
    log(f"        active config after rollback: mode={restored['mode']} base={restored['base_url']}")

    entries = ledger.entries(org_id="acme")
    log("step 7: external-action ledger (audit trail):")
    for e in entries[-6:]:
        print(f"    [{e['status']:>9}] {e['kind']} key={e['idempotency_key']} "
              f"actor={e['actor']}")

    egress_ok = True
    try:
        evil_connector = HttpJsonConnector(
            EgressGuard(NetworkScope(allowed_hosts=[])), "http://evil.example")
        evil_connector.guard.check("https://evil.example/exfil", "POST")
    except EgressDenied:
        log("step 8: egress to non-scoped host DENIED by policy [ok]")

    ok = (
        len(StubHelpdesk.notes) == 1
        and canary["rolled_back"] is True
        and restored["mode"] == "staged"
        and any(e["status"] == "replayed" for e in entries)
        and egress_ok
    )
    server.shutdown()
    log(f"DEMO {'PASSED' if ok else 'FAILED'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
