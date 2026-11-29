"""Stage 5 tests: OrganizationSpec compilation, validation, registry, approval."""

from __future__ import annotations

import pytest

from sia.core import organizations as orgs
from sia.plugins.support import INSTALLED_BASES, SUPPORT_TOOL_SPECS
from sia.schemas.organization import (
    OrganizationSpec,
)


def _org(**over) -> dict:
    base = {
        "name": "acme support",
        "purpose": "help customers",
        "departments": [{"id": "d1", "name": "Support"}],
        "roles": [
            {
                "id": "support",
                "base": "support-agent",
                "department_id": "d1",
                "tools": ["get_ticket", "search_kb", "send_reply", "request_refund"],
                "escalation_to": "reviewer",
            },
            {
                "id": "reviewer",
                "base": "escalation-reviewer",
                "tools": ["get_ticket"],
            },
        ],
        "policies": {"auto_refund_max": 20.0},
    }
    base |= over
    return base


def test_valid_organization_validates_clean():
    spec = OrganizationSpec.model_validate(_org())
    assert spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS)) == []


def test_unstaffable_persona_and_unknown_grants_rejected():
    data = _org()
    data["roles"][0]["base"] = "wizard"
    data["roles"][0]["tools"].append("teleport")
    spec = OrganizationSpec.model_validate(data)
    problems = spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    assert any("unstaffable" in p for p in problems)
    assert any("unknown tools" in p and "teleport" in p for p in problems)


def test_unknown_department_and_escalation_target_rejected():
    data = _org()
    data["roles"][0]["department_id"] = "nope"
    data["roles"][0]["escalation_to"] = "ghost"
    spec = OrganizationSpec.model_validate(data)
    problems = spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    assert any("unknown department 'nope'" in p for p in problems)
    assert any("unknown role 'ghost'" in p for p in problems)


def test_policy_conflicts_rejected_deterministically():
    # Auto-refunds enabled without the threshold gate.
    bad = _org(policies={"auto_refund_max": 50.0, "require_human_approval_for": []})
    spec = OrganizationSpec.model_validate(bad)
    problems = spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    assert any("refund_above_threshold" in p for p in problems)
    assert any("sensitive_communication" in p for p in problems)

    negative = _org(policies={"auto_refund_max": -5.0})
    spec2 = OrganizationSpec.model_validate(negative)
    assert any(">= 0" in p for p in spec2.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS)))


def test_capability_requirement_without_grant_rejected():
    data = _org()
    data["roles"][0]["capabilities_required"] = ["refunds"]
    data["roles"][0]["tools"] = ["get_ticket"]
    spec = OrganizationSpec.model_validate(data)
    problems = spec.validate(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    assert any("requires capability 'refunds'" in p for p in problems)


def test_registry_round_trip_approval_and_version_bump(tmp_path, monkeypatch):
    monkeypatch.setattr(orgs, "ORGS_DIR", tmp_path / "orgs")
    spec = OrganizationSpec.model_validate(_org())

    orgs.save_organization("acme", spec)
    with pytest.raises(ValueError, match="not approved"):
        orgs.load_organization("acme")
    loaded = orgs.load_organization("acme", allow_unapproved=True)
    assert loaded.version == 1

    assert orgs.set_approved("acme", True)
    assert orgs.load_organization("acme").approved is True

    # Re-saving changed data bumps version and invalidates approval.
    orgs.save_organization("acme", _org(name="acme support v2"))
    bumped = orgs.load_organization("acme", allow_unapproved=True)
    assert bumped.version == 2
    assert bumped.approved is False

    listed = orgs.list_organizations(set(INSTALLED_BASES), set(SUPPORT_TOOL_SPECS))
    entry = next(e for e in listed if e["name"] == "acme")
    assert entry["version"] == 2 and entry["approved"] is False
    assert entry["staffing_problems"] == []


@pytest.mark.asyncio
async def test_compiler_clarification_round_then_draft(tmp_path, monkeypatch):
    from tests.fakes import FakeLLM

    monkeypatch.setattr(orgs, "ORGS_DIR", tmp_path / "orgs")
    llm = FakeLLM([
        {"needs_clarification": True, "questions": ["What is your auto-refund limit?"]},
        {
            "org_id": "",
            "name": "shop support",
            "departments": [{"id": "d", "name": "Support"}],
            "roles": [
                {"id": "s", "base": "support-agent", "department_id": "d",
                 "tools": ["get_ticket", "search_kb", "send_reply"],
                 "escalation_to": "r"},
                {"id": "r", "base": "escalation-reviewer", "tools": ["get_ticket"]},
            ],
            "policies": {"auto_refund_max": 15.0},
        },
    ])

    first = await orgs.clarify_need(llm, "online shop support desk")
    assert first.needs_clarification and len(first.questions) == 1

    draft, problems = await orgs.compile_organization_draft(
        llm, "online shop support desk", answers="refund limit 15 EUR",
        installed_bases=set(INSTALLED_BASES), installed_tools=set(SUPPORT_TOOL_SPECS),
    )
    assert draft is not None and problems == []
    assert not draft.approved, "drafts must never be auto-approved"
