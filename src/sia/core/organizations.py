"""Organization registry + NL compiler (Stage 5).

Mirrors the teams/workflows registries: compiled OrganizationSpec drafts are
versioned YAML under config/orgs/, never usable by runs until a specific
version is human-approved. The compiler is bounded: at most one clarification
round, deterministic validation afterwards.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from sia.schemas.organization import OrganizationSpec

ORGS_DIR = Path("config/orgs")


def orgs_dir() -> Path:
    ORGS_DIR.mkdir(parents=True, exist_ok=True)
    return ORGS_DIR


def _safe_name(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in "-_").rstrip() or "org"


def org_file(name: str) -> Path:
    return orgs_dir() / f"{_safe_name(name)}.yaml"


def save_organization(name: str, spec: OrganizationSpec | dict[str, Any]) -> Path:
    """Persist an organization; saving over an existing name bumps version."""
    data = spec.model_dump(mode="json") if isinstance(spec, OrganizationSpec) else dict(spec)
    existing = org_file(name)
    if existing.exists():
        try:
            prev = yaml.safe_load(existing.read_text(encoding="utf-8-sig")) or {}
            data["version"] = int(prev.get("version", 1)) + 1
            # A changed document invalidates the previous approval.
            data["approved"] = False
        except Exception:  # noqa: BLE001 - broken file just gets overwritten
            data["version"] = 1
    safe = _safe_name(name)
    path = orgs_dir() / f"{safe}.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def load_organization(name: str, *, allow_unapproved: bool = False) -> OrganizationSpec:
    path = org_file(name)
    if not path.exists():
        raise KeyError(f"unknown organization '{name}' (no {path})")
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    spec = OrganizationSpec.model_validate(data)
    if not allow_unapproved and not bool(data.get("approved", False)):
        raise ValueError(f"organization '{name}' exists but is not approved for runs")
    return spec


def list_organizations(installed_bases: set[str], installed_tools: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in sorted(orgs_dir().glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
            spec = OrganizationSpec.model_validate(data)
            problems = spec.validate(installed_bases, installed_tools)
            out.append({
                "name": p.stem,
                "org_id": spec.org_id,
                "title": spec.name,
                "version": spec.version,
                "approved": bool(data.get("approved", False)),
                "staffing_problems": problems,
                "roles": [r.id for r in spec.roles],
            })
        except Exception as err:  # noqa: BLE001 - surface broken files in UI
            out.append({"name": p.stem, "error": str(err)[:200]})
    return out


def set_approved(name: str, approved: bool) -> bool:
    path = org_file(name)
    if not path.exists():
        return False
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    data["approved"] = approved
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return True


# -- NL compilation -----------------------------------------------------------

class OrgClarification(BaseModel):
    needs_clarification: bool
    questions: list[str] = []


ORG_CLARIFY_INSTRUCTION = (
    "You are compiling an organization design. Decide whether the description "
    "below is missing MATERIAL decisions - things that would materially change "
    "the organization or authorize consequential actions (refunds, external "
    "communication). Ask at most 3 short questions; otherwise say no "
    "clarification is needed."
)

ORG_COMPILE_INSTRUCTION = (
    "Compile this description into an OrganizationSpec for a customer-support "
    "organization. Rules: role base must be one of the provided installed "
    "personas; tools only from the provided tool catalog; when a role needs a "
    "capability, either set capabilities_required to EXACTLY one of the listed "
    "capability ids (and grant that capability's tools) or list concrete tools; "
    "every refund-capable or reply-capable role must declare its tools "
    "explicitly; escalation_to must reference another role id; policies carry "
    "thresholds as numbers - put thresholds in policies, never in prompts; "
    "include departments when the description implies separation of duties."
)


def _capability_lines() -> str:
    from sia.schemas.organization import CAPABILITIES

    return "; ".join(
        f"{cid} = tools {v['tools']}" for cid, v in CAPABILITIES.items()
    )


async def clarify_need(llm: Any, description: str) -> OrgClarification:
    return await llm.complete_structured(
        OrgClarification,
        [
            {"role": "system", "content": ORG_CLARIFY_INSTRUCTION},
            {"role": "user", "content": description[:4000]},
        ],
        role="planner",
        temperature=0.0,
    )


async def compile_organization_draft(
    llm: Any,
    description: str,
    *,
    answers: str = "",
    installed_bases: set[str],
    installed_tools: set[str],
) -> tuple[OrganizationSpec | None, list[str]]:
    """Description -> validated draft. Returns (spec, unresolved_problems).

    The draft is NEVER auto-approved; staffing/policy validation runs against
    the actually-installed capability catalog so unsupported designs surface
    as concrete problems instead of runtime surprises.
    """
    user_parts = [
        f"Installed personas: {sorted(installed_bases)}",
        f"Tool catalog: {sorted(installed_tools)}",
        f"Capability ids: {_capability_lines()}",
        f"Description:\n{description[:6000]}",
    ]
    if answers.strip():
        user_parts.append(f"Operator answers to clarification questions:\n{answers[:2000]}")
    draft = await llm.complete_structured(
        OrganizationSpec,
        [
            {"role": "system", "content": ORG_COMPILE_INSTRUCTION},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ],
        role="planner",
        temperature=0.1,
    )
    draft.org_id = draft.org_id or f"org-{uuid.uuid4().hex[:6]}"
    # Safety floors are STRUCTURAL, not stylistic (§18): refunds above the
    # auto limit and external communication on sensitive tickets always
    # require human approval, even when a description or draft forgets them.
    floors = {"refund_above_threshold", "sensitive_communication"}
    draft.policies.require_human_approval_for = sorted(
        set(draft.policies.require_human_approval_for) | floors
    )
    problems = draft.validate(set(installed_bases), set(installed_tools))
    if problems:
        return None, problems
    return draft, []
