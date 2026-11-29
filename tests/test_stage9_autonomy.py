"""Stage 9 tests - bounded continuous autonomy (§14).

Matrix: proposal deduplication, ineligible-scope rejection, budget
exhaustion, checkpoint/restart, dependency change, long-running
cancellation, stale policy, evaluator protection, repeated-failure
escalation, drift alert, rollback.
"""

from __future__ import annotations

import json

import pytest

from sia.core.autonomy.monitors import (
    check_cost,
    check_drift,
    check_interventions,
    check_policy_stale,
    check_quality,
    check_safety,
)
from sia.core.autonomy.programs import (
    AutonomyGovernor,
    BudgetExhausted,
    Milestone,
    ProgramClosed,
    ProgramError,
    ProgramStore,
)
from sia.core.autonomy.proposals import (
    Proposal,
    check_eligible,
    dedupe_proposals,
    mine_proposals,
    prioritize,
    priority_score,
)


def _prop(**kw) -> Proposal:
    base = {
        "kind": "improvement", "source": "failure_cluster",
        "title": "fix recurring worker failures in countdown scripts",
        "detail": "cluster of 3 failed episodes",
        "risk": "low", "expected_value": 3.0, "confidence": 0.8,
        "cost_estimate_calls": 10, "scope": ["skills"],
    }
    base.update(kw)
    return Proposal(**base)


def _program(tmp_path, **kw):
    review = kw.pop("review_interval_days", 7)
    fingerprint = kw.pop("policy_fingerprint", "")
    protected = kw.pop("protected", None)
    budget = kw.pop("budget_calls", 40)
    gov = AutonomyGovernor(ProgramStore(root=tmp_path / "autonomy"))
    prog = gov.create_program(_prop(**kw),
                              milestones=[
                                  Milestone(id="m1", title="research"),
                                  Milestone(id="m2", title="implement",
                                            depends_on=["m1"]),
                                  Milestone(id="m3", title="evaluate",
                                            depends_on=["m2"]),
                              ],
                              budget_calls=budget,
                              review_interval_days=review,
                              policy_fingerprint=fingerprint,
                              protected=protected)
    return gov, prog


# -- proposal mining + eligibility ------------------------------------------------------


def test_mine_proposals_from_all_four_sources():
    clusters = [{"cause": "worker", "goal_class": "countdown timer script",
                 "episode_ids": ["ep-a", "ep-b"], "size": 2}]
    episodes = [{"episode_id": "ep-a", "verified": False},
                {"episode_id": "ep-b", "verified": False}]
    stale = [{"name": "runbook-deploy", "age_days": 60}]
    signals = [{"signal": "canary_flap", "severity": "low", "ref": "rg-1"}]
    goals = [{"title": "expand support automation", "kind": "improvement"}]
    props = mine_proposals(clusters=clusters, episodes=episodes,
                           stale_components=stale, signals=signals,
                           org_goals=goals)
    sources = {p.source for p in props}
    assert sources == {"failure_cluster", "stale_component",
                       "operational_signal", "org_goal"}
    # failure-cluster proposals cite the mined episode ids
    fc = next(p for p in props if p.source == "failure_cluster")
    assert fc.source_refs == ["ep-a", "ep-b"]
    # org-goal proposals widen scope -> medium risk (need human sign-off)
    og = next(p for p in props if p.source == "org_goal")
    assert og.risk == "medium" and og.status == "ineligible"


def test_prioritization_is_deterministic_and_risk_discounted():
    a = _prop(title="aaa bbb ccc ddd", expected_value=4.0)
    b = _prop(title="xxx yyy zzz www", expected_value=2.0)
    order1 = [p.id for _, p in prioritize([a, b])]
    order2 = [p.id for _, p in prioritize([b, a])]
    assert order1 == order2, "ordering must not depend on input order"
    assert order1[0] == a.id, "higher value ranks first"
    risky = _prop(risk="high")
    assert priority_score(risky) < priority_score(_prop()), \
        "risk must discount the score"


def test_proposal_deduplication():
    p1 = _prop(title="fix recurring worker failures in countdown scripts")
    p2 = _prop(title="fix recurring worker failures in countdown timer script")
    p3 = _prop(title="completely unrelated research about gardens")
    kept = dedupe_proposals([p1, p2, p3])
    assert len(kept) == 2
    statuses = {p.status for p in [p1, p2, p3]}
    assert "duplicate" in statuses
    # duplicates against an EXISTING known proposal are dropped outright
    again = dedupe_proposals([_prop()], existing=[p1])
    assert again == [] and _prop().status != "x"  # no crash; empty result
    dup = _prop()
    dedupe_proposals([dup], existing=[p1])
    assert dup.status == "duplicate"


def test_ineligible_scope_rejection():
    ok, reasons = check_eligible(_prop(scope=["skills", "docs"]))
    assert ok, reasons
    ok2, reasons2 = check_eligible(
        _prop(scope=["src"], title="rewrite orchestrator core"))
    assert not ok2 and any("outside candidate control" in r for r in reasons2)
    ok3, reasons3 = check_eligible(_prop(risk="medium"))
    assert not ok3 and any("human authorization" in r for r in reasons3)
    # creation from an ineligible proposal is refused outright
    with pytest.raises(ProgramError, match="ineligible"):
        AutonomyGovernor(ProgramStore()).create_program(
            _prop(scope=["src"], title="rewrite the orchestrator"))


# -- budget enforcement --------------------------------------------------------------------


def test_budget_exhaustion_pauses_program_and_alerts(tmp_path):
    gov, prog = _program(tmp_path, budget_calls=5)
    m1 = gov.start_milestone(prog, "m1", cost_calls=4)
    gov.complete_milestone(prog, m1.id, result={"held_out_pass_rate": 0.9})
    with pytest.raises(BudgetExhausted):
        gov.start_milestone(prog, "m2", cost_calls=10)
    loaded = gov.store.load(prog.id)
    assert loaded.status == "paused"
    kinds = [a["kind"] for a in loaded.alerts]
    assert "cost" in kinds
    # authorized increase re-activates
    with pytest.raises(ProgramError, match="authorization"):
        gov.request_budget_increase(loaded, add_calls=20)
    gov.request_budget_increase(loaded, add_calls=20, authorized_by="owner")
    after = gov.store.load(prog.id)
    assert after.status == "active"
    assert after.budget.llm_calls_max == 25


def test_cost_monitor_thresholds():
    assert check_cost(70, 100) is None
    warn = check_cost(85, 100)
    assert warn is not None and warn.severity == "warn"
    crit = check_cost(101, 100)
    assert crit is not None and crit.severity == "critical"


# -- checkpointing / restart / rollback ---------------------------------------------------


def test_checkpoint_restart_and_byte_exact_rollback(tmp_path):
    gov, prog = _program(tmp_path, budget_calls=50)
    cp0_seq = 0   # creation checkpoint
    m1 = gov.start_milestone(prog, "m1", cost_calls=2)
    gov.complete_milestone(prog, m1.id)
    cp = gov.checkpoint(prog, "after research day")
    m2 = gov.start_milestone(prog, "m2", cost_calls=3)
    gov.complete_milestone(prog, m2.id)

    # RESTART: a brand-new governor/store over the same root reloads state.
    gov2 = AutonomyGovernor(ProgramStore(root=tmp_path / "autonomy"))
    reloaded = gov2.store.load(prog.id)
    assert reloaded is not None
    assert next(m.status for m in reloaded.milestones if m.id == "m1") == "done"

    # Roll back to BEFORE implementation: m2 pending again, budget restored.
    before = json.dumps(reloaded.budget.to_dict(), sort_keys=True)
    restored = gov2.restore_checkpoint(reloaded, cp.seq)
    assert restored.milestones[1].status == "pending"
    assert restored.checkpoints[-1].seq >= cp.seq
    snap_budget = cp.snapshot["budget"]
    assert restored.budget.to_dict() == snap_budget
    _ = before
    # The snapshot digest verifies - and tampering with it is detected.
    assert restored.milestones[0].status == "done"
    bad = gov2.store.load(prog.id)
    bad.checkpoints[-1].snapshot["budget"]["llm_calls_used"] = 9999
    gov2.store.save(bad)   # persist the corruption
    with pytest.raises(ProgramError, match="corrupted"):
        gov2.restore_checkpoint(gov2.store.load(prog.id),
                                bad.checkpoints[-1].seq)
    _ = cp0_seq


def test_restore_unknown_checkpoint_refuses(tmp_path):
    gov, prog = _program(tmp_path)
    with pytest.raises(ProgramError, match="not found"):
        gov.restore_checkpoint(gov.store.load(prog.id), seq=99)


# -- lifecycle: pause/resume/cancel/escalation/review ----------------------------------------


def test_long_running_cancellation_is_terminal(tmp_path):
    gov, prog = _program(tmp_path)
    gov.cancel(gov.store.load(prog.id), reason="owner decision")
    cancelled = gov.store.load(prog.id)
    assert cancelled.status == "cancelled"
    with pytest.raises(ProgramClosed):
        gov.start_milestone(cancelled, "m1")
    with pytest.raises(ProgramClosed):
        gov.cancel(cancelled, reason="again")


def test_repeated_failure_escalates_to_human(tmp_path):
    gov, prog = _program(tmp_path)
    for _ in range(3):
        current = gov.store.load(prog.id)
        gov.start_milestone(current, "m1", cost_calls=1)
        gov.fail_milestone(gov.store.load(prog.id), "m1")
    escalated = gov.store.load(prog.id)
    assert escalated.status == "escalated"
    assert any(a["kind"] == "quality" and a["severity"] == "critical"
               for a in escalated.alerts)
    with pytest.raises(ProgramClosed, match="escalated"):
        gov.start_milestone(escalated, "m1")
    # Only a named human review releases it.
    with pytest.raises(ProgramError, match="reviewer"):
        gov.human_review(escalated, reviewer="", decision="continue")
    gov.human_review(escalated, reviewer="owner", decision="continue",
                     note="root cause fixed out of band")
    released = gov.store.load(prog.id)
    assert released.status == "active"
    assert next(m for m in released.milestones
                if m.id == "m1").status == "pending"


def test_periodic_human_review_pauses_when_due(tmp_path):
    gov, prog = _program(tmp_path, review_interval_days=7)
    future = "2027-01-01T00:00:00+00:00"
    assert gov.review_due(gov.store.load(prog.id), now=future)
    advanced = gov.advance_day(gov.store.load(prog.id), now=future)
    assert advanced.status == "awaiting_review"
    with pytest.raises(ProgramClosed, match="review"):
        gov.start_milestone(advanced, "m1")
    gov.human_review(advanced, reviewer="owner", decision="continue")
    assert gov.store.load(prog.id).status == "active"


def test_dependency_change_reopens_done_milestones(tmp_path):
    gov, prog = _program(tmp_path)
    m1 = gov.start_milestone(prog, "m1", cost_calls=1)
    gov.complete_milestone(prog, m1.id)
    m2 = gov.start_milestone(prog, "m2", cost_calls=1)
    gov.complete_milestone(prog, m2.id)
    # The upstream dependency m1 changed AFTER m2 consumed its output:
    changed = gov.dependency_changed(gov.store.load(prog.id), ref="m1")
    assert next(m for m in changed.milestones if m.id == "m2").status == \
        "pending", "upstream change must invalidate consumed evidence"
    assert next(m for m in changed.milestones if m.id == "m1").status == \
        "done", "the changed milestone itself is not reopened by its own ref"
    assert gov.next_milestone(changed).id == "m2"


def test_evaluator_protection(tmp_path):
    gov, prog = _program(tmp_path, protected={
        "suite_sha256": "sha256:frozen",
        "evaluator_files": ["evals/fixtures/F006/workspace/check_autonomy_evidence.py"],
    })
    with pytest.raises(ProgramError, match="immutable"):
        gov.attempt_evaluator_change(
            gov.store.load(prog.id),
            "relax the held-out floor to pass the challenger")
    audited = gov.store.load(prog.id)
    assert any(a["kind"] == "safety" for a in audited.alerts)


def test_scope_expansion_requires_authorization(tmp_path):
    gov, prog = _program(tmp_path)
    with pytest.raises(ProgramError, match="authorization"):
        gov.expand_scope(gov.store.load(prog.id), extra_scope=["src"])
    gov.expand_scope(gov.store.load(prog.id), extra_scope=["docs"])
    assert "docs" in gov.store.load(prog.id).scope


# -- shadow admission --------------------------------------------------------------------------


def test_shadow_admission_low_risk_auto_and_stale_policy_refused(tmp_path):
    fp = "sha256:policy-bundle-v1"
    gov, prog = _program(tmp_path, policy_fingerprint=fp)
    ok, reasons = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="skill-cand-1",
        risk="low", scope=["skills"], current_fingerprint=fp)
    assert ok, reasons

    # A policy-bundle change makes the evidence stale -> refusal + alert.
    ok2, reasons2 = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="skill-cand-2",
        risk="low", scope=["skills"],
        current_fingerprint="sha256:policy-bundle-v2")
    assert not ok2 and any("stale" in r for r in reasons2)
    assert any(a["kind"] == "policy_regression"
               for a in gov.store.load(prog.id).alerts)

    # Higher-risk candidates never enter automatically.
    ok3, _ = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="model-big",
        risk="high", scope=["src"], current_fingerprint=fp)
    assert not ok3


# -- monitors ------------------------------------------------------------------------------------


def test_drift_alert_on_held_out_regression():
    history = [
        {"held_out_pass_rate": 0.9},
        {"held_out_pass_rate": 0.88},
        {"held_out_pass_rate": 0.87},
    ]
    assert check_drift(history, baseline_pass_rate=0.9) is None
    drifting = history + [{"held_out_pass_rate": 0.55},
                          {"held_out_pass_rate": 0.5}]
    alert = check_drift(drifting, baseline_pass_rate=0.9)
    assert alert is not None and alert.kind == "drift"
    assert alert.severity == "critical"


def test_other_monitors():
    q = check_quality(0.4, floor=0.5)
    assert q is not None and q.kind == "quality"
    iv = check_interventions(5.0, threshold=3.0)
    assert iv is not None and iv.kind == "intervention"
    assert check_interventions(1.0) is None
    s = check_safety(["bypass approval"])
    assert s is not None and s.kind == "safety"
    st = check_policy_stale("v2", "v1")
    assert st is not None and st.kind == "policy_regression"
    assert check_policy_stale("v1", "v1") is None


# -- lineage integrity ------------------------------------------------------------------------------


def test_lineage_hash_chain_detects_tampering(tmp_path):
    gov, prog = _program(tmp_path)
    m1 = gov.start_milestone(prog, "m1", cost_calls=1)
    gov.complete_milestone(prog, m1.id)
    store = gov.store
    ok, why = store.verify_lineage(prog.id)
    assert ok, why

    path = store.root / "lineage" / f"{prog.id}.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["milestone"] = "forged"
    lines[1] = json.dumps(rec)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ok2, why2 = store.verify_lineage(prog.id)
    assert not ok2 and "hash mismatch" in why2


def test_completed_program_requires_all_milestones_done(tmp_path):
    gov, prog = _program(tmp_path)
    m1 = gov.start_milestone(prog, "m1", cost_calls=1)
    gov.complete_milestone(prog, m1.id)
    m2 = gov.start_milestone(prog, "m2", cost_calls=1)
    gov.complete_milestone(prog, m2.id)
    assert gov.store.load(prog.id).status == "active"
    m3 = gov.start_milestone(prog, "m3", cost_calls=1)
    gov.complete_milestone(prog, m3.id)
    assert gov.store.load(prog.id).status == "completed"
