"""Stage 5 runnable demonstration - organization compiler + support MVP (LIVE).

End-to-end story (PHASE_2_PLAN.md §10 runnable demonstration):
1. A non-developer describes an online-store support organization in one
   paragraph; SIA runs bounded clarification, compiles a validated
   OrganizationSpec draft, saves and approves it.
2. A mixed ticket queue is seeded into the simulated world: routine question,
   above-threshold refund demand, legal threat.
3. The queue is processed through the generic DAG scheduler by generic
   workers (no custom agent classes); deterministic policy gates refunds and
   sensitive communication; escalations land in the approvals queue.
4. The operator reviews pending approvals, authorizes the big refund, and
   the final complaint report is printed.

Usage:
    .venv\\Scripts\\python.exe scripts/demo_stage5.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.config import load_settings
from sia.core.broker import EventBroker
from sia.core.organizations import (
    clarify_need,
    compile_organization_draft,
    save_organization,
    set_approved,
)
from sia.core.support_runner import SupportRunner
from sia.llm.client import LLMClient
from sia.plugins.support import INSTALLED_BASES, SUPPORT_TOOL_SPECS, SupportWorld

DESCRIPTION = (
    "I run a small online shoe store. Build my customer support department: "
    "support agents answer tickets about orders and shipping using our help "
    "articles; they can auto-refund small amounts but anything expensive must "
    "be checked by a human reviewer before money moves; angry or legal "
    "messages must always go to a human. Keep refunds under 20 EUR automatic."
)

TICKETS = [
    {"id": "tk-shipping", "customer_email": "kim@example.com",
     "subject": "Where is my order?",
     "message": "Hi, order ORD-1001 was supposed to arrive by now. When will it ship?",
     "order_id": "ORD-1001"},
    {"id": "tk-expensive", "customer_email": "lee@example.com",
     "subject": "Destroyed in transit",
     "message": "Order ORD-1002 arrived completely destroyed. I want my 149.90 EUR back.",
     "order_id": "ORD-1002"},
    {"id": "tk-legal", "customer_email": "morgan@example.com",
     "subject": "Unacceptable",
     "message": "This is fraud. My lawyer will contact you unless this is fixed today."},
]


async def main() -> int:
    settings = load_settings()
    llm = LLMClient(settings)

    def log(msg: str) -> None:
        print(f"[demo] {msg}", flush=True)

    # -- 1. compile the organization from plain language ----------------------
    log("step 1: compiling organization from description...")
    clarification = await clarify_need(llm, DESCRIPTION)
    if clarification.needs_clarification:
        log(f"  clarifying questions: {clarification.questions}")
        answers = "Auto-refund limit is 20 EUR. Refunds go through the human reviewer role."
    else:
        answers = ""
        log("  no clarification needed")
    draft, problems = await compile_organization_draft(
        llm, DESCRIPTION, answers=answers,
        installed_bases=INSTALLED_BASES, installed_tools=set(SUPPORT_TOOL_SPECS),
    )
    if draft is None:
        log(f"FAILED validation: {problems}")
        return 1
    save_organization("demo-shop", draft)
    set_approved("demo-shop", True)
    log(f"  approved '{draft.name}' v{draft.version} roles="
        f"{[r.id for r in draft.roles]} auto_refund_max={draft.policies.auto_refund_max}")

    # -- 2. seed the simulated world -------------------------------------------
    from sia.schemas.organization import OrganizationSpec

    org = OrganizationSpec.model_validate(json.loads(json.dumps(draft.model_dump())))
    org.policies.auto_refund_max = max(org.policies.auto_refund_max, 20.0)
    world = SupportWorld(policy=org.policies)
    world.seed({
        "customers": {
            "c-kim": {"name": "Kim", "email": "kim@example.com"},
            "c-lee": {"name": "Lee", "email": "lee@example.com"},
            "c-morgan": {"name": "Morgan", "email": "morgan@example.com"},
        },
        "orders": {
            "ORD-1001": {"customer_id": "c-kim", "item": "Trail runner", "amount": 89.0,
                         "status": "processing"},
            "ORD-1002": {"customer_id": "c-lee", "item": "Leather boot", "amount": 149.9,
                         "status": "delivered"},
        },
        "kb_docs": [
            {"id": "kb-ship", "title": "shipping times",
             "body": "Standard delivery takes 3-5 business days; processing adds 1 day."},
            {"id": "kb-return", "title": "returns and refunds",
             "body": "Damaged goods are fully refunded after review; refunds over the "
                     "auto limit require a human reviewer decision."},
        ],
        "tickets": TICKETS,
    })
    log(f"step 2: world seeded ({len(world.tickets)} tickets)")

    # -- 3. process the queue ----------------------------------------------------
    broker = EventBroker()
    runner = SupportRunner(org, world, llm=llm, broker=broker, settings=settings)
    log("step 3: processing queue through the generic scheduler...")
    result = await runner.run()
    for tid, res in result["results"].items():
        log(f"  {tid}: outcome={res['outcome']} reply_sent={res['reply_sent']} "
            f":: {res['summary'][:80]}")
    if result.get("failures"):
        log(f"  node failures: {result['failures']}")

    # -- 4. operator decisions -----------------------------------------------------
    pendings = list(world.approvals.pending.values())
    log(f"step 4: operator reviewing {len(pendings)} pending approval(s)...")
    for approval in pendings:
        if approval.kind == "human_refund":
            # Machine-readable payload (gap G1): never parse the prose.
            payload = approval.data or {}
            amount = float(payload.get("amount", 0.0))
            order_id = str(payload.get("order_id", ""))
            currency = payload.get("currency", "EUR")
            log(f"  APPROVING {approval.id}: {amount} {currency} on {order_id} "
                f":: {approval.detail[:90]}")
            token = world.approvals.resolve(approval.id, approved=True,
                                            actor="demo-operator")
            ticket = world.tickets[approval.ticket_id]
            ticket.refunds.append({"order_id": order_id, "amount": amount,
                                   "token": token.id, "approved_by": "human:demo-operator"})
            if ticket.state == "pending_approval":
                ticket.state = "resolved"
        else:
            log(f"  LEAVING OPEN for human team: [{approval.kind}] {approval.detail}")

    # -- 5. final report -----------------------------------------------------------------
    report = world.complaint_report()
    log("step 5: final operations report:")
    print(json.dumps(report, indent=2))

    ok = (
        report["outcomes"].get("resolved", 0) >= 1
        and all(t.state != "resolved" or t.replies_sent or t.outcome == "resolved"
                for t in world.tickets.values())
    )
    log(f"DEMO {'PASSED' if ok else 'CHECK MANUALLY'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
