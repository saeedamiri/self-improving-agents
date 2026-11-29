"""Stage 9 verifier acceptance tests (2026-08-25).

Pins the governance gaps the stage-9 acceptance review found - each test
encodes one §14 invariant that was violated before the fix:

- HONEST BUDGETS: milestones can only complete/fail from 'active', i.e.
  after start_milestone charged their cost; no free completion.
- TERMINALITY / HUMAN CONTROL: completed/cancelled programs accept NO
  mutations anywhere; escalated/awaiting_review gate all work behind a
  named human review; shadow admission writes nothing to terminal programs.
- BYTE-EXACT ROLLBACK: checkpoint #0 (creation) restores pristine state;
  snapshots capture the review clock + shadow admissions too; cancelled
  programs are never resurrected by a restore.
"""

from __future__ import annotations

import pytest

from sia.core.autonomy.programs import (
    AutonomyGovernor,
    BudgetExhausted,
    Milestone,
    ProgramClosed,
    ProgramError,
    ProgramStore,
)
from sia.core.autonomy.proposals import Proposal


def _gov(tmp_path) -> AutonomyGovernor:
    return AutonomyGovernor(ProgramStore(root=tmp_path / "autonomy"))


def _prop() -> Proposal:
    return Proposal(kind="improvement", source="failure_cluster",
                    title="fix recurring worker failures in countdown scripts",
                    risk="low", expected_value=3.0, confidence=0.8,
                    cost_estimate_calls=10, scope=["skills"])


def _program(tmp_path, budget_calls: int = 40):
    gov = _gov(tmp_path)
    prog = gov.create_program(
        _prop(),
        milestones=[Milestone(id="m1", title="research"),
                    Milestone(id="m2", title="implement",
                              depends_on=["m1"])],
        budget_calls=budget_calls)
    return gov, prog


# -- honest budgets ------------------------------------------------------------------------


def test_completion_requires_started_and_paid_milestone(tmp_path):
    gov, prog = _program(tmp_path)
    fresh = gov.store.load(prog.id)
    with pytest.raises(ProgramError, match="not active"):
        gov.complete_milestone(fresh, "m1")
    started = gov.start_milestone(fresh, "m1", cost_calls=3)
    assert started.status == "active"
    used_after_start = gov.store.load(prog.id).budget.llm_calls_used
    assert used_after_start == 3, "the cost is charged at START"
    gov.complete_milestone(gov.store.load(prog.id), "m1")
    after = gov.store.load(prog.id)
    assert next(m for m in after.milestones if m.id == "m1").status == "done"
    assert after.budget.llm_calls_used == 3


def test_fail_also_requires_started_attempt(tmp_path):
    gov, prog = _program(tmp_path)
    with pytest.raises(ProgramError, match="not active"):
        gov.fail_milestone(gov.store.load(prog.id), "m1")
    gov.start_milestone(gov.store.load(prog.id), "m1", cost_calls=1)
    failed = gov.fail_milestone(gov.store.load(prog.id), "m1")
    assert next(m for m in failed.milestones
                if m.id == "m1").status == "pending"


def test_no_free_completion_while_budget_paused(tmp_path):
    gov, prog = _program(tmp_path, budget_calls=4)
    m1 = gov.start_milestone(prog, "m1", cost_calls=3)
    gov.complete_milestone(gov.store.load(prog.id), m1.id)
    with pytest.raises(BudgetExhausted):
        gov.start_milestone(gov.store.load(prog.id), "m2", cost_calls=5)
    paused = gov.store.load(prog.id)
    assert paused.status == "paused"
    # Even ignoring the pause gate, m2 was never paid for:
    with pytest.raises(ProgramError, match="not active"):
        gov.complete_milestone(paused, "m2")
    assert paused.budget.llm_calls_used == 3, "no uncharged work happened"


# -- terminality / human control ------------------------------------------------------------


def test_terminal_programs_accept_no_mutations(tmp_path):
    gov, prog = _program(tmp_path)
    gov.cancel(gov.store.load(prog.id), reason="done with it")
    cancelled = gov.store.load(prog.id)
    lineage_before = len(gov.store.read_lineage(prog.id))
    with pytest.raises(ProgramClosed):
        gov.checkpoint(cancelled, "sneaky")
    with pytest.raises(ProgramClosed):
        gov.request_budget_increase(cancelled, add_calls=10,
                                    authorized_by="owner")
    with pytest.raises(ProgramClosed):
        gov.expand_scope(cancelled, extra_scope=["docs"])
    with pytest.raises(ProgramClosed):
        gov.dependency_changed(cancelled, ref="m1")
    with pytest.raises(ProgramClosed):
        gov.human_review(cancelled, reviewer="owner", decision="continue")
    ok, reasons = gov.admit_shadow_candidate(
        cancelled, candidate_name="c-x", risk="low", scope=["skills"],
        current_fingerprint=None)
    assert not ok and "cancelled" in reasons[0]
    assert len(gov.store.read_lineage(prog.id)) == lineage_before, \
        "terminal program's lineage journal must never grow"


def test_work_gated_behind_review_and_escalation_states(tmp_path):
    gov, prog = _program(tmp_path)
    m1 = gov.start_milestone(prog, "m1", cost_calls=1)

    # awaiting_review: work refuses, but completing an ALREADY-STARTED
    # milestone also refuses - review gates everything.
    gov.human_review(gov.store.load(prog.id), reviewer="owner",
                     decision="continue")   # resets clock only
    future = "2027-06-01T00:00:00+00:00"
    gov.advance_day(gov.store.load(prog.id), now=future)
    gated = gov.store.load(prog.id)
    assert gated.status == "awaiting_review"
    with pytest.raises(ProgramClosed):
        gov.complete_milestone(gated, m1.id)
    with pytest.raises(ProgramClosed):
        gov.fail_milestone(gated, m1.id)
    with pytest.raises(ProgramClosed):
        gov.advance_day(gated, now=future)

    # escalation: same hard gate.
    gov.human_review(gated, reviewer="owner", decision="continue")
    for _ in range(3):
        cur = gov.store.load(prog.id)
        if next(m for m in cur.milestones if m.id == "m1").status != "active":
            gov.start_milestone(cur, "m1", cost_calls=1)
        gov.fail_milestone(gov.store.load(prog.id), "m1")
    esc = gov.store.load(prog.id)
    assert esc.status == "escalated"
    with pytest.raises(ProgramClosed):
        gov.complete_milestone(esc, "m1")


# -- byte-exact rollback ---------------------------------------------------------------------


def test_creation_checkpoint_restores_pristine_state(tmp_path):
    """The verifier's headline finding: checkpoint #0 had no snapshot, so
    rollback to the pre-work state was impossible."""
    gov, prog = _program(tmp_path)
    m1 = gov.start_milestone(prog, "m1", cost_calls=7)
    gov.complete_milestone(gov.store.load(prog.id), m1.id)
    dirty = gov.store.load(prog.id)
    assert dirty.budget.llm_calls_used == 7

    restored = gov.restore_checkpoint(dirty, 0)   # creation checkpoint
    assert restored.budget.llm_calls_used == 0
    assert restored.budget.llm_calls_max == dirty.budget.llm_calls_max
    assert [m.status for m in restored.milestones] == ["pending", "pending"]
    assert restored.metrics_history == []
    assert restored.shadow_admissions == []


def test_rollback_captures_review_clock_and_shadow_admissions(tmp_path):
    gov, prog = _program(tmp_path)
    cp = gov.checkpoint(gov.store.load(prog.id), "clean state")
    clock_at_cp = cp.snapshot["last_review_at"]
    gov.admit_shadow_candidate(gov.store.load(prog.id),
                               candidate_name="c-after-cp", risk="low",
                               scope=["skills"], current_fingerprint=None)
    gov.human_review(gov.store.load(prog.id), reviewer="owner",
                     decision="continue")   # moves last_review_at forward
    drifted = gov.store.load(prog.id)
    assert len(drifted.shadow_admissions) == 1
    assert drifted.last_review_at >= clock_at_cp

    restored = gov.restore_checkpoint(drifted, cp.seq)
    assert restored.shadow_admissions == [], \
        "post-checkpoint admissions must not survive the rollback"
    assert restored.last_review_at == clock_at_cp, \
        "review clock rewinds to the snapshot"


def test_restore_never_resurrects_a_cancelled_program(tmp_path):
    gov, prog = _program(tmp_path)
    gov.cancel(gov.store.load(prog.id))
    with pytest.raises(ProgramClosed):
        gov.restore_checkpoint(gov.store.load(prog.id), 0)


def test_completed_program_rejects_budget_increase_but_allows_operator_rollback(
        tmp_path):
    gov, prog = _program(tmp_path, budget_calls=40)
    for mid in ("m1", "m2"):
        gov.start_milestone(gov.store.load(prog.id), mid, cost_calls=2)
        gov.complete_milestone(gov.store.load(prog.id), mid)
    done = gov.store.load(prog.id)
    assert done.status == "completed"
    with pytest.raises(ProgramClosed):
        gov.request_budget_increase(done, add_calls=10,
                                    authorized_by="owner")
    # The one sanctioned post-terminal operation is restore-to-checkpoint
    # by an operator (reopens work explicitly).
    reopened = gov.restore_checkpoint(done, 0)
    assert reopened.status == "active"