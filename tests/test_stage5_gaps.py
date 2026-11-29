"""Stage 5 spec-gap probes (PHASE_2_PLAN.md §10 - Organization Compiler and
Customer-Support MVP).

The committed slice passes the exit-gate behaviors exercised by the builder's
suite. The probe below encodes a defect FOUND DURING VERIFIER REVIEW
(2026-08-24) that is EXPECTED TO FAIL until fixed:

  G1 ApprovalTokens carry only prose; the human-refund minting endpoint
     reconstructs amount/order_id by string-splitting `detail`, which
     corrupts financial records when customer text contains ordinary words.

Reproduction of the corruption (verified before writing this probe):
    reason = "item was broken on arrival: packaging crushed"
    detail = "149.9 EUR exceeds auto_refund_max 0.0 on ORD-1002: item was
              broken on arrival: packaging crushed"
    server/main.py::decide_approval does detail.split(" on ")[-1].split(":")[0]
    -> order_id == "arrival"   (payout recorded against a nonexistent order)

Implement structured payloads on ApprovalToken, make decide_approval read
them, then flip this probe to passing and keep it. Never delete these to
make the suite green.
"""

from __future__ import annotations

import asyncio
import json

from sia.plugins.support import SupportWorld


def test_gap_approval_tokens_carry_machine_readable_payload():
    """§10 exit gate: refund policy cannot be bypassed - and refund EVIDENCE
    must not be corruptible by customer text. A pending human_refund token
    must expose amount/order_id as machine-readable fields (token.data dict,
    or JSON-parseable detail), so downstream minting never string-parses
    prose that includes untrusted customer words."""
    async def scenario():
        w = SupportWorld()  # default policy: auto_refund_max 0.0 -> all refunds need human
        w.orders["ORD-1002"] = {"id": "ORD-1002", "total": 149.9, "status": "delivered"}
        w.add_ticket({"id": "t", "customer_email": "lee@example.com",
                      "subject": "Destroyed in transit",
                      "message": "it arrived destroyed", "order_id": "ORD-1002"})
        res = await w.tool_request_refund(
            "t", "ORD-1002", 149.9, "item was broken on arrival: packaging crushed"
        )
        assert res.ok is False and res.denial, "above-threshold refund must be held for approval"
        tok_id = json.loads(res.denial)["pending_approval_id"]
        tok = w.approvals.pending[tok_id]

        payload = getattr(tok, "data", None)
        if not payload:
            try:
                payload = json.loads(tok.detail)
            except (ValueError, TypeError):
                payload = None
        assert isinstance(payload, dict) and payload.get("order_id") == "ORD-1002", (
            f"ApprovalToken carries no machine-readable payload; consumers are "
            f"forced to parse prose (detail={tok.detail!r}) which corrupts "
            f"refund records when reasons contain words like 'on' "
            f"(PHASE_2_PLAN.md §10 / review gap G1)"
        )
        assert float(payload["amount"]) == 149.9

    asyncio.run(scenario())
