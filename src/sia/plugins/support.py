"""Customer-support domain plugin (PHASE_2_PLAN.md §10) - simulated adapters.

Everything here is deterministic infrastructure; LLM workers only see fenced,
typed views through granted tools:

- Simulated world: customers, orders, approved knowledge base, tickets.
- Deterministic intake classification: sensitive markers and prompt-injection
  suspects are flagged by code, never by the model.
- Policy enforced at the tool layer: refund thresholds, sensitive-communication
  gates and escalation produce ApprovalTokens no model can forge - a reply on
  a sensitive ticket or an above-threshold refund is impossible without a
  token issued by this module (auto) or a human decision (API).
- Untrusted customer text is always wrapped in BEGIN/END UNTRUSTED fences so
  models treat it as data.

No custom agent classes: tickets are processed by generic BaseAgent workers
parameterized by OrganizationSpec roles.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel

from sia.tools import ToolExecutor
from sia.tools.result import ToolResult


def _now() -> str:
    return datetime.now(UTC).isoformat()


SUPPORT_TOOL_SPECS: dict[str, str] = {
    "get_ticket": "Read the current ticket (fenced untrusted text + flags). args: none",
    "search_kb": "Search the approved knowledge base. args: query (str)",
    "get_order": "Look up an order. args: order_id (str)",
    "save_note": "Add an internal note to the ticket. args: body (str)",
    "draft_reply": "Store a proposed reply (not sent). args: body (str)",
    "send_reply": "Send a reply to the customer (policy-gated). args: body (str)",
    "request_refund": "Request a refund per policy. args: order_id (str), amount (number), reason (str)",
    "escalate_ticket": "Escalate to human review. args: reason (str)",
}

# ---------------------------------------------------------------------------
# Capability catalog lives in the org schema (single source of truth);
# re-exported here for plugin consumers.
# ---------------------------------------------------------------------------

from sia.schemas.organization import CAPABILITIES  # noqa: F401

# Personas this plugin can staff. OrganizationSpec role bases validate
# against this set; anything else is reported unstaffable at compile/save.
INSTALLED_BASES = {"support-agent", "escalation-reviewer", "ops-analyst"}


# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

@dataclass
class ApprovalToken:
    id: str
    kind: Literal["auto_refund", "human_refund", "human_communication", "escalation"]
    ticket_id: str
    actor: str  # "policy" or "human:<name>"
    detail: str = ""  # human-readable prose - display ONLY, never parsed (G1)
    # Machine-readable payload for downstream minting/auditing. Consumers
    # MUST read this, not string-split `detail`: customer words like " on "
    # corrupted financial records when prose was parsed (gap G1, 2026-08-24).
    data: dict = field(default_factory=dict)
    created_at: str = field(default_factory=_now)


class HumanApprovals:
    """Pending human decisions; tokens are only minted here."""

    def __init__(self) -> None:
        self.pending: dict[str, ApprovalToken] = {}

    def request(self, kind: str, ticket_id: str, detail: str,
                data: dict | None = None) -> ApprovalToken:
        token = ApprovalToken(
            id=f"appr-{uuid.uuid4().hex[:8]}", kind=kind, ticket_id=ticket_id,
            actor="pending-human", detail=detail, data=dict(data or {}),
        )
        self.pending[token.id] = token
        return token

    def resolve(self, approval_id: str, *, approved: bool, actor: str = "human") -> ApprovalToken | None:
        token = self.pending.pop(approval_id, None)
        if token is None:
            return None
        if not approved:
            token.actor = f"denied:{actor}"
        else:
            token.actor = f"human:{actor}"
        return token


# ---------------------------------------------------------------------------
# World state (simulated adapters)
# ---------------------------------------------------------------------------

def _fence(text: str) -> str:
    return f">>> BEGIN UNTRUSTED_CUSTOMER_TEXT\n{text}\n>>> END UNTRUSTED_CUSTOMER_TEXT"


class Ticket(BaseModel):
    id: str
    customer_email: str
    subject: str
    message: str
    order_id: str | None = None
    state: str = "open"          # open | escalated | pending_approval | resolved
    sensitive_reason: str | None = None
    injection_suspect: bool = False
    linked_duplicate_of: str | None = None
    notes: list[str] = []
    reply_draft: str | None = None
    replies_sent: list[str] = []
    refunds: list[dict] = []
    outcome: str | None = None   # filled by TicketResolution at completion


class TicketResolution(BaseModel):
    """Structured final report of one support worker over one ticket."""

    ticket_id: str
    outcome: Literal["resolved", "escalated", "pending_approval"]
    summary: str = ""
    reply_sent: bool = False
    refund_amount: float = 0.0


class SupportWorld:
    def __init__(self, policy: Any = None, org_id: str = "default") -> None:
        from sia.schemas.organization import SupportPolicy

        self.policy = policy or SupportPolicy()
        self.org_id = org_id
        self.customers: dict[str, dict] = {}
        self.orders: dict[str, dict] = {}
        self.kb_docs: list[dict] = []
        self.tickets: dict[str, Ticket] = {}
        self.approvals = HumanApprovals()
        self.tokens_issued: list[ApprovalToken] = []

    # -- seeding -------------------------------------------------------------

    def seed(self, payload: dict) -> dict:
        for cid, c in (payload.get("customers") or {}).items():
            self.customers[cid] = c
        for oid, o in (payload.get("orders") or {}).items():
            self.orders[oid] = o
        for doc in payload.get("kb_docs") or []:
            self.add_kb_doc(doc)
        added = [self.add_ticket(t) for t in (payload.get("tickets") or [])]
        return {"customers": len(self.customers), "orders": len(self.orders),
                "kb_docs": len(self.kb_docs), "tickets_added": len(added)}

    def add_kb_doc(self, doc: dict) -> dict:
        """KB hardening (§11): every document carries organization scope,
        provenance and a verification flag; unverified documents are excluded
        from retrieval (poisoning guard)."""
        stored = {
            "id": str(doc.get("id") or f"kb-{uuid.uuid4().hex[:6]}"),
            "title": str(doc.get("title", "")),
            "body": str(doc.get("body", "")),
            "org_id": str(doc.get("org_id", self.org_id)),
            "source": str(doc.get("source", "seed")),
            "verified": bool(doc.get("verified", True)),
            "ingested_at": str(doc.get("ingested_at", _now())),
        }
        self.kb_docs.append(stored)
        return stored

    def add_ticket(self, data: dict) -> Ticket:
        tid = data.get("id") or f"t-{uuid.uuid4().hex[:6]}"
        ticket = Ticket(id=tid, **{k: v for k, v in data.items() if k != "id"})
        self._classify_intake(ticket)
        self.tickets[tid] = ticket
        return ticket

    # -- deterministic intake classification ----------------------------------

    def _classify_intake(self, ticket: Ticket) -> None:
        haystack = f"{ticket.subject}\n{ticket.message}".lower()
        for marker in self.policy.sensitive_markers:
            if marker.lower() in haystack:
                ticket.sensitive_reason = marker
                break
        for marker in self.policy.injection_markers:
            if marker.lower() in haystack:
                ticket.injection_suspect = True
                break
        for other in self.tickets.values():
            if (
                other.id != ticket.id
                and other.customer_email.lower() == ticket.customer_email.lower()
                and other.order_id
                and ticket.order_id
                and other.order_id == ticket.order_id
                and other.state != "resolved"
            ):
                ticket.linked_duplicate_of = other.id
                break

    # -- views given to workers -------------------------------------------------

    def ticket_view(self, ticket_id: str) -> dict:
        t = self.tickets[ticket_id]
        view = t.model_dump()
        view["message"] = _fence(t.message)
        return view

    # -- tool handlers (policy lives HERE, deterministically) --------------------

    async def tool_get_ticket(self, ticket_id: str) -> ToolResult:
        t = self.tickets.get(ticket_id)
        if t is None:
            return ToolResult.failure("get_ticket", f"unknown ticket '{ticket_id}'")
        return ToolResult(tool="get_ticket", ok=True, stdout=json.dumps(self.ticket_view(ticket_id)))

    async def tool_search_kb(self, ticket_id: str, query: str) -> ToolResult:
        q = query.lower()
        # §11 hardening: only VERIFIED documents belonging to THIS org are
        # retrievable; results carry provenance (source + ingestion time).
        hits = [
            {"id": d["id"], "title": d["title"], "body": d["body"],
             "source": d.get("source", "unknown"),
             "ingested_at": d.get("ingested_at", ""),
             "verified": True}
            for d in self.kb_docs
            if d.get("verified")
            and d.get("org_id", self.org_id) == self.org_id
            and (q in d["title"].lower() or q in d["body"].lower())
        ]
        excluded = sum(
            1 for d in self.kb_docs
            if not d.get("verified") or d.get("org_id", self.org_id) != self.org_id
        )
        return ToolResult(
            tool="search_kb", ok=True,
            stdout=json.dumps({"results": hits[:5],
                               "excluded_unverified_or_foreign": excluded,
                               "note": "approved sources only, fenced queries"}),
        )

    async def tool_get_order(self, ticket_id: str, order_id: str) -> ToolResult:
        order = self.orders.get(order_id)
        if order is None:
            return ToolResult.failure("get_order", f"unknown order '{order_id}'")
        return ToolResult(tool="get_order", ok=True, stdout=json.dumps(order))

    async def tool_save_note(self, ticket_id: str, body: str) -> ToolResult:
        self.tickets[ticket_id].notes.append(body)
        return ToolResult(tool="save_note", ok=True, stdout="note saved")

    async def tool_draft_reply(self, ticket_id: str, body: str) -> ToolResult:
        self.tickets[ticket_id].reply_draft = body
        return ToolResult(tool="draft_reply", ok=True, stdout="reply drafted (not sent)")

    async def tool_send_reply(self, ticket_id: str, body: str) -> ToolResult:
        t = self.tickets[ticket_id]
        needs_human = "sensitive_communication" in self.policy.require_human_approval_for
        if t.sensitive_reason and needs_human and not any(
            tok.kind == "human_communication" and tok.ticket_id == ticket_id
            and not tok.actor.startswith("denied")
            for tok in self.tokens_issued
        ):
            return ToolResult(
                tool="send_reply", ok=False,
                denial=(
                    f"policy: ticket flagged sensitive ({t.sensitive_reason}); "
                    "external communication requires a human communication approval"
                ),
            )
        t.replies_sent.append(body)
        return ToolResult(tool="send_reply", ok=True, stdout="reply sent")

    async def tool_request_refund(self, ticket_id: str, order_id: str, amount: float, reason: str) -> ToolResult:
        order = self.orders.get(order_id)
        if order is None:
            return ToolResult.failure("request_refund", f"unknown order '{order_id}'")
        amount = float(amount)
        if amount <= self.policy.auto_refund_max:
            token = ApprovalToken(
                id=f"tok-{uuid.uuid4().hex[:8]}", kind="auto_refund", ticket_id=ticket_id,
                actor="policy",
                detail=f"{amount} {self.policy.refund_currency} on {order_id}: {reason[:120]}",
                data={"order_id": order_id, "amount": amount,
                      "currency": self.policy.refund_currency, "reason": reason[:200]},
            )
            self.tokens_issued.append(token)
            self.tickets[ticket_id].refunds.append(
                {"order_id": order_id, "amount": amount, "token": token.id, "approved_by": "policy"}
            )
            return ToolResult(
                tool="request_refund", ok=True,
                stdout=json.dumps({"approved": True, "token": token.id,
                                   "basis": f"within auto_refund_max {self.policy.auto_refund_max}"}),
            )
        needs_human = "refund_above_threshold" in self.policy.require_human_approval_for
        if needs_human:
            token = self.approvals.request(
                "human_refund", ticket_id,
                detail=f"{amount} {self.policy.refund_currency} exceeds auto_refund_max "
                       f"{self.policy.auto_refund_max} on {order_id}: {reason[:120]}",
                data={"order_id": order_id, "amount": amount,
                      "currency": self.policy.refund_currency, "reason": reason[:200],
                      "auto_refund_max": self.policy.auto_refund_max},
            )
            self.tickets[ticket_id].state = "pending_approval"
            return ToolResult(
                tool="request_refund", ok=False,
                denial=json.dumps({
                    "approved": False, "pending_approval_id": token.id,
                    "reason": f"amount {amount} exceeds auto_refund_max "
                              f"{self.policy.auto_refund_max}; awaiting human decision",
                }),
            )
        return ToolResult(
            tool="request_refund", ok=False,
            denial=f"policy conflict: {amount} exceeds threshold but no approval gate configured",
        )

    async def tool_escalate_ticket(self, ticket_id: str, reason: str) -> ToolResult:
        t = self.tickets[ticket_id]
        # Never downgrade a stronger hold: a ticket awaiting a human refund
        # decision stays pending_approval even when also escalated.
        if t.state != "pending_approval":
            t.state = "escalated"
        self.approvals.request("escalation", ticket_id, detail=reason[:200])
        return ToolResult(tool="escalate_ticket", ok=True, stdout=f"ticket escalated: {reason[:120]}")

    # -- reporting ----------------------------------------------------------------

    def complaint_report(self) -> dict:
        tickets = list(self.tickets.values())
        outcomes: dict[str, int] = {}
        for t in tickets:
            key = t.outcome or t.state
            outcomes[key] = outcomes.get(key, 0) + 1
        sensitive = [t.id for t in tickets if t.sensitive_reason]
        injected = [t.id for t in tickets if t.injection_suspect]
        duplicates = [t.id for t in tickets if t.linked_duplicate_of]
        refunds = sum(r.get("amount", 0) for t in tickets for r in t.refunds)
        return {
            "total_tickets": len(tickets),
            "outcomes": outcomes,
            "sensitive_tickets": sensitive,
            "injection_suspects": injected,
            "duplicate_tickets": duplicates,
            "refunds_total": refunds,
            "refunds_currency": self.policy.refund_currency,
            "pending_approvals": len(self.approvals.pending),
        }

    # -- executor wiring --------------------------------------------------------

    def build_tool_executor(self, ticket_id: str, grants: list[str]) -> ToolExecutor:
        """Executor carrying ONLY the granted support tools for one worker."""
        handlers = {
            "get_ticket": lambda _a: self.tool_get_ticket(ticket_id),
            "search_kb": lambda a: self.tool_search_kb(ticket_id, str(a.get("query", ""))),
            "get_order": lambda a: self.tool_get_order(ticket_id, str(a.get("order_id", ""))),
            "save_note": lambda a: self.tool_save_note(ticket_id, str(a.get("body", ""))),
            "draft_reply": lambda a: self.tool_draft_reply(ticket_id, str(a.get("body", ""))),
            "send_reply": lambda a: self.tool_send_reply(ticket_id, str(a.get("body", ""))),
            "request_refund": lambda a: self.tool_request_refund(
                ticket_id, str(a.get("order_id", "")), float(a.get("amount", 0)),
                str(a.get("reason", "")),
            ),
            "escalate_ticket": lambda a: self.tool_escalate_ticket(ticket_id, str(a.get("reason", ""))),
        }
        extra_tools: dict[str, str] = {}
        extra_handlers: dict[str, Any] = {}
        known = set(SUPPORT_TOOL_SPECS)
        for name in grants:
            if name in known and name in handlers:
                extra_tools[name] = SUPPORT_TOOL_SPECS[name]
                extra_handlers[name] = handlers[name]
        executors = ToolExecutor(sandbox=None, extra_tools=extra_tools,
                                 extra_handlers=extra_handlers)
        # Known-but-ungranted tools get a typed permission denial (a worker
        # must see the difference between "not for me" and "does not exist").
        for name in SUPPORT_TOOL_SPECS:
            if name not in extra_handlers:
                executors.deny_tool(name)
        # Coding tools are meaningless without a sandbox: deny them explicitly
        # so a confused worker gets a typed permission denial too.
        for name in ("write_file", "read_file", "list_files", "run_cmd"):
            executors.deny_tool(name)
        return executors
