"""SEAM-04: the security stack under composition (S6 × environment).

One flow exercising the full chain: secret lease → egress guard → signed
artifact-bound approval → ledger execution → failure compensation. Every
layer refuses BEFORE the next one runs, and every refusal is audited.
"""

from __future__ import annotations

import pytest
from helpers import make_settings

from sia.core.action_control import EgressDenied, EgressGuard, NetworkScope
from sia.core.action_ledger import ExternalActionLedger
from sia.core.approval_signing import (
    ActionSigner,
    ExpiredApproval,
    ReplayedApproval,
    artifact_digest,
)
from sia.core.secrets import SecretBroker, SecretLeaseError


async def test_full_chain_lease_egress_signature_ledger_compensation(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SIA_ENABLE_STAGED_MUTATION", "1")
    _ = make_settings(tmp_path)

    # 1. Secret broker: a short-lived credential dies mid-flow.
    broker = SecretBroker(load_env=False)
    broker.set_secret("acme", "payments", "api_key", "sk-live-aa11bb22")
    lease = broker.issue_lease("acme", "payments", ttl_seconds=60)
    values, _l = broker.resolve(lease.token)
    assert values["api_key"] == "sk-live-aa11bb22"
    broker.revoke(lease.token)   # e.g., rotation mid-program
    with pytest.raises(SecretLeaseError):
        broker.resolve(lease.token)

    # 2. Egress guard denies a foreign host BEFORE any request is built.
    scope = NetworkScope(allowed_hosts=["127.0.0.1"],
                         allowed_methods=["POST"],
                         data_classes_allowed=["public"])
    guard = EgressGuard(scope)
    with pytest.raises(EgressDenied):
        guard.check("https://evil.example/exfiltrate", "POST")

    # 3. Signed approval binds the EXACT artifact; replay is refused.
    signer = ActionSigner("svc-key")
    body = '{"refund": 89.99}'
    tok = signer.sign({"kind": "external_action", "subject": "ticket/t1",
                       "artifact_digest": artifact_digest(body)},
                      ttl_seconds=60)
    payload = signer.verify(tok, expected_kind="external_action",
                            expected_subject="ticket/t1",
                            artifact_digest=artifact_digest(body))
    assert payload["subject"] == "ticket/t1"
    with pytest.raises(ReplayedApproval):
        signer.verify(tok, expected_kind="external_action",
                      expected_subject="ticket/t1",
                      artifact_digest=artifact_digest(body))
    with pytest.raises(ExpiredApproval):
        stale = ActionSigner("svc-key").sign(
            {"kind": "external_action", "subject": "ticket/t1",
             "artifact_digest": artifact_digest(body)}, ttl_seconds=-5)
        signer.verify(stale, expected_kind="external_action",
                      expected_subject="ticket/t1",
                      artifact_digest=artifact_digest(body))

    # 4. Ledger: success recorded exactly once; a failing mutation records
    #    the failure and compensation UNDOES the earlier success.
    ledger = ExternalActionLedger(tmp_path / "actions.jsonl")
    state = {"posted": 0}

    async def post():
        state["posted"] += 1
        return {"ok": True, "note_id": "n1"}

    out = await ledger.execute(idempotency_key="m-1", fn=post,
                               kind="connector.post_note",
                               org_id="acme", subject="ticket/t1",
                               actor="support-agent",
                               approval_action_id=payload["action_id"])
    assert out["ok"] is True and state["posted"] == 1

    async def boom():
        raise RuntimeError("connector exploded mid-mutation")

    with pytest.raises(RuntimeError):
        await ledger.execute(idempotency_key="m-2", fn=boom,
                             kind="connector.post_note",
                             org_id="acme", subject="ticket/t2",
                             actor="support-agent",
                             approval_action_id=payload["action_id"])

    undone = []

    async def undo(original):
        undone.append(original["idempotency_key"])
        state["posted"] -= 1

    comp = await ledger.compensate(original_key="m-1", fn=undo,
                                   actor="ops-manager",
                                   reason="canary quality drop")
    assert comp["compensated"] is True and undone == ["m-1"]
    assert state["posted"] == 0

    statuses = [e["status"] for e in ledger.entries()]
    assert "succeeded" in statuses and "failed" in statuses
    comp_entries = [e for e in ledger.entries()
                    if str(e.get("kind", "")).startswith("compensation")]
    assert comp_entries and comp_entries[0]["metadata"]["reason"]
