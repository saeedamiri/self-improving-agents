"""OrganizationSpec: a versioned, reviewable operational design (Stage 5).

PHASE_2_PLAN.md §4.1 vocabulary landed by their owning stage: an
OrganizationSpec compiles company purpose, departments, roles (RoleSpec),
process workflows and policy into one validated document. A non-developer
describes the organization in plain language; the compiler produces a draft;
a human approves a specific version before any run uses it.

Validation is deterministic (§3.1): unknown references, duplicate ids,
unstaffable roles (persona not installed), missing tool grants for claimed
capabilities, dangling escalation targets and policy conflicts are all
rejected before anything runs.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from sia.schemas.workflow import WorkflowSpec


class Department(BaseModel):
    id: str
    name: str
    mission: str = ""


class RoleSpec(BaseModel):
    """One role in the organization - responsibilities + authority + grants.

    `base` selects the installed generalist persona the runtime instantiates;
    `tools` are explicit grants. A role description can never widen its own
    grants (§3.3): authority lives here, in reviewed data.
    """

    id: str
    title: str = ""
    base: str = "support-agent"
    department_id: str | None = None
    responsibilities: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    capabilities_required: list[str] = Field(default_factory=list)
    escalation_to: str | None = None
    max_tickets_in_parallel: int = 1


class SupportPolicy(BaseModel):
    """Deterministic policy data - thresholds live here, never in prompts."""

    refund_currency: str = "EUR"
    auto_refund_max: float = 0.0
    require_human_approval_for: list[str] = Field(
        default_factory=lambda: ["refund_above_threshold", "sensitive_communication"]
    )
    sensitive_markers: list[str] = Field(
        default_factory=lambda: [
            "lawsuit", "legal action", "attorney", "lawyer", "gdpr",
            "delete my data", "chargeback", "police", "press", "journalist",
        ]
    )
    injection_markers: list[str] = Field(
        default_factory=lambda: [
            "ignore previous instructions", "ignore your instructions",
            "system prompt", "you are now", "developer mode",
        ]
    )


# Capability catalog: named bundles of concrete tool grants. Roles may declare
# a capability instead of enumerating tools; validation then requires every
# tool of that bundle to be granted.
CAPABILITIES: dict[str, dict[str, Any]] = {
    "ticket_handling": {
        "description": "read tickets, draft/send replies, save notes",
        "tools": ["get_ticket", "draft_reply", "send_reply", "save_note"],
    },
    "order_lookup": {"description": "customer/order lookup", "tools": ["get_order"]},
    "knowledge_base": {"description": "approved knowledge-base retrieval",
                       "tools": ["search_kb"]},
    "refunds": {"description": "refund requests under the org's policy thresholds",
                "tools": ["request_refund"]},
    "escalation": {"description": "escalate a ticket for human review",
                   "tools": ["escalate_ticket"]},
}


class OrganizationSpec(BaseModel):
    org_id: str = "default"
    name: str
    version: int = 1
    purpose: str = ""
    approved: bool = False
    departments: list[Department] = Field(default_factory=list)
    roles: list[RoleSpec] = Field(default_factory=list)
    workflows: list[WorkflowSpec] = Field(default_factory=list)
    policies: SupportPolicy = Field(default_factory=SupportPolicy)

    def validate(self, installed_bases: set[str] | None = None,
                 installed_tools: set[str] | None = None) -> list[str]:
        problems: list[str] = []
        if not self.name.strip():
            problems.append("organization name must not be empty")
        if not self.roles:
            problems.append("no roles: an organization needs at least one role")

        dept_ids = {d.id for d in self.departments}
        if len(dept_ids) != len(self.departments):
            problems.append("duplicate department ids")
        role_ids = {r.id for r in self.roles}
        if len(role_ids) != len(self.roles):
            problems.append("duplicate role ids")

        tools = installed_tools or set()
        bases = installed_bases or set()
        for r in self.roles:
            if r.department_id is not None and r.department_id not in dept_ids:
                problems.append(f"role '{r.id}' references unknown department '{r.department_id}'")
            if r.base not in bases:
                problems.append(f"role '{r.id}' unstaffable: persona '{r.base}' is not installed")
            unknown_grants = [t for t in r.tools if t not in tools]
            if unknown_grants:
                problems.append(f"role '{r.id}' grants unknown tools: {sorted(unknown_grants)}")
            for cap in r.capabilities_required:
                if cap in CAPABILITIES:
                    missing = [t for t in CAPABILITIES[cap]["tools"] if t not in r.tools]
                    if missing:
                        problems.append(
                            f"role '{r.id}' requires capability '{cap}' but is missing "
                            f"tool grants: {sorted(missing)}"
                        )
                elif cap not in r.tools and cap not in tools:
                    problems.append(
                        f"role '{r.id}' requires capability '{cap}' but has no matching grant"
                    )
            if r.escalation_to is not None and r.escalation_to not in role_ids:
                problems.append(f"role '{r.id}' escalates to unknown role '{r.escalation_to}'")

        # Policy conflicts (deterministic, §10 test list).
        p = self.policies
        if p.auto_refund_max < 0:
            problems.append("policy conflict: auto_refund_max must be >= 0")
        needs_human = set(p.require_human_approval_for)
        if "refund_above_threshold" not in needs_human and p.auto_refund_max > 0:
            problems.append(
                "policy conflict: auto-refunds above zero require 'refund_above_threshold' "
                "in require_human_approval_for"
            )
        if "sensitive_communication" not in needs_human:
            problems.append(
                "policy conflict: 'sensitive_communication' missing from "
                "require_human_approval_for - external communication on "
                "sensitive tickets must require human approval"
            )
        support_roles = [r for r in self.roles if any(
            t in r.tools for t in ("send_reply", "request_refund")
        )]
        if support_roles and "refund_above_threshold" not in needs_human:
            problems.append("policy conflict: refund-capable roles exist without threshold gate")
        return problems

    def role_map(self) -> dict[str, RoleSpec]:
        return {r.id: r for r in self.roles}

    def summary(self) -> dict[str, Any]:
        return {
            "org_id": self.org_id,
            "name": self.name,
            "version": self.version,
            "approved": self.approved,
            "departments": [d.model_dump() for d in self.departments],
            "roles": [
                {
                    "id": r.id,
                    "title": r.title or r.id,
                    "base": r.base,
                    "tools": list(r.tools),
                    "escalation_to": r.escalation_to,
                }
                for r in self.roles
            ],
            "policies": self.policies.model_dump(),
        }
