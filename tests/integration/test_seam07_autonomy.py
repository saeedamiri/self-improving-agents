"""SEAM-07: governance graph → bounded autonomy - S9 over S7/S8 state.

Proposals mined from clusters of REAL run journals; ineligible scope
refuses; a program runs milestones with real artifact probes across
simulated days; forced restart; periodic review self-pause; budget
exhaustion + authorized-only increase; shadow admission couples to the
LIVE model-policy store - promoting a tuned route upstream makes the
program's evidence stale and the next admission is refused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json

from helpers import (
    isolate_autonomy_registry,
    isolate_models_registry,
    make_settings,
    new_run_id,
)
from tests.fakes import FakeStore

from sia.config import SandboxConfig
from sia.core.autonomy.monitors import check_drift
from sia.core.autonomy.programs import (
    AUTONOMY_DIR,
    AutonomyGovernor,
    Milestone,
    ProgramClosed,
    ProgramError,
    ProgramStore,
)
from sia.core.autonomy.proposals import (
    dedupe_proposals,
    mine_proposals,
)
from sia.core.broker import EventBroker
from sia.core.episodes import cluster_failures, mine_runs
from sia.core.orchestrator import Orchestrator
from sia.core.tuning.registries import ActivePolicyStore


def _fingerprint(store: ActivePolicyStore) -> str:
    return "sha256:" + hashlib.sha256(
        json.dumps(store._read(), sort_keys=True).encode()).hexdigest()


async def _produce_failure_cluster(settings) -> list[dict]:
    """One approved run + one human-rejected run through the REAL spine."""
    llm = _shared_llm()
    rid_a, rid_b = new_run_id(), new_run_id()
    for rid, goal, decision in (
            (rid_a, "autonomy seed success s5", ("approve", "")),
            (rid_b, "autonomy seed reject r2", ("reject", "nope"))):
        orch = Orchestrator(settings, FakeStore(), EventBroker(), llm=llm)
        task = asyncio.create_task(orch.execute(rid, goal))
        while not task.done() and rid not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        assert orch.decide(rid, *decision)
        await asyncio.wait_for(task, timeout=60)
    episodes = mine_runs([rid_a, rid_b], settings.run_root,
                         settings.skills_dir / "episodes")
    return [c.__dict__ for c in cluster_failures(episodes, min_size=1)]


def _shared_llm():
    from test_seam05_evidence_learning import _merge, _world

    return OrchestratorLLM(_merge(_world("autonomy seed success s5"),
                                  _world("autonomy seed reject r2")))


def OrchestratorLLM(scripts):
    from helpers import ScriptedLLM

    return ScriptedLLM(scripts)


async def test_proposals_to_completed_program_with_live_policy_coupling(
        tmp_path, monkeypatch):
    aut_root = isolate_autonomy_registry(tmp_path, monkeypatch)
    models_root = isolate_models_registry(tmp_path, monkeypatch)

    settings = make_settings(tmp_path)
    settings.sandbox = SandboxConfig(mode="local")

    # ---- 1. mine proposals from REAL failure evidence ----------------------
    clusters = await _produce_failure_cluster(settings)
    props = dedupe_proposals(mine_proposals(clusters=clusters))
    eligible = [p for p in props if p.status == "eligible"]
    assert eligible, "the worker-failure cluster must yield an eligible fix"
    fc = next(p for p in eligible if p.source == "failure_cluster")
    assert fc.source_refs, "cluster proposals must cite mined episode ids"

    # ---- 2. ineligible-scope refusal ----------------------------------------
    gov = AutonomyGovernor(ProgramStore())
    from sia.core.autonomy.proposals import Proposal

    wide = Proposal(kind="improvement", source="org_goal",
                    title="rewrite orchestrator core",
                    risk="medium", scope=["src"])
    try:
        gov.create_program(wide)
        raise AssertionError("ineligible proposal must refuse")
    except ProgramError:
        pass

    # ---- 3. governed program over the eligible proposal ---------------------
    active_store = ActivePolicyStore()
    fp = _fingerprint(active_store)
    prog = gov.create_program(
        fc,
        goal="reduce recurring failures via governed playbook",
        milestones=[Milestone(id="research", title="study cluster"),
                    Milestone(id="implement", title="draft playbook",
                              depends_on=["research"]),
                    Milestone(id="evaluate", title="evaluate",
                              depends_on=["implement"])],
        budget_calls=12, days_max=6, review_interval_days=7,
        policy_fingerprint=fp, now="2026-09-01T08:00:00+00:00")
    art = tmp_path / "artifacts" / prog.id
    art.mkdir(parents=True, exist_ok=True)

    # ---- 4. days 1-2: work + checkpoints ------------------------------------
    gov.start_milestone(prog, "research", cost_calls=2)
    (art / "analysis.md").write_text(f"episodes: {fc.source_refs}",
                                     encoding="utf-8")
    gov.complete_milestone(prog, "research",
                           result={"held_out_pass_rate": 0.8})
    cp1 = gov.checkpoint(gov.store.load(prog.id), "day 1",
                         now="2026-09-01T18:00:00+00:00")
    gov.start_milestone(gov.store.load(prog.id), "implement", cost_calls=6)
    pb = art / "playbook.md"
    pb.write_text("Verify exact output before declaring done.",
                  encoding="utf-8")
    gov.complete_milestone(gov.store.load(prog.id), "implement",
                           result={"held_out_pass_rate": 0.85})
    cp2 = gov.checkpoint(gov.store.load(prog.id), "day 2",
                         now="2026-09-02T18:00:00+00:00")

    # ---- 5. FORCED RESTART ---------------------------------------------------
    gov = AutonomyGovernor(ProgramStore())     # fresh instance, same root
    reloaded = gov.store.load(prog.id)
    ok_chain, why = gov.store.verify_lineage(prog.id)
    assert ok_chain, why
    assert next(m.status for m in reloaded.milestones
                if m.id == "research") == "done"
    assert len(reloaded.checkpoints) >= 3   # creation + day1 + day2

    # ---- 6. periodic review self-pause ---------------------------------------
    gov.advance_day(gov.store.load(prog.id), now="2026-09-09T09:00:00+00:00")
    gated = gov.store.load(prog.id)
    assert gated.status == "awaiting_review"
    try:
        gov.start_milestone(gated, "evaluate", cost_calls=1)
        raise AssertionError("work during review must refuse")
    except ProgramClosed:
        pass
    gov.human_review(gated, reviewer="owner", decision="continue")

    # ---- 7. budget exhaustion + authorized-only increase ---------------------
    try:
        gov.start_milestone(gov.store.load(prog.id), "evaluate",
                            cost_calls=5)   # 8 used of 12
        raise AssertionError("budget must hard-stop")
    except __import__("sia.core.autonomy.programs",
                      fromlist=["BudgetExhausted"]).BudgetExhausted:
        pass
    paused = gov.store.load(prog.id)
    assert paused.status == "paused"
    try:
        gov.request_budget_increase(paused, add_calls=10)
        raise AssertionError("unauthorized increase must refuse")
    except ProgramError:
        pass
    gov.request_budget_increase(gov.store.load(prog.id), add_calls=10,
                                authorized_by="owner")

    # ---- 8. SHADOW ADMISSION couples to the LIVE model-policy store ----------
    ok_admit, reasons = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="cand-playbook-v1",
        risk="low", scope=["skills"], current_fingerprint=_fingerprint(active_store))
    assert ok_admit, reasons

    # UPSTREAM PROMOTION (S8): a tuned route goes live -> fingerprint moves.
    active_store.apply("coder",
                       {"provider": "zen", "model": "tuned-arm-v2"},
                       fallback_route={"provider": "zen", "model": "base"},
                       candidate_name="coder-sft-upstream")
    ok_stale, stale_reasons = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="cand-playbook-v2",
        risk="low", scope=["skills"], current_fingerprint=_fingerprint(active_store))
    assert not ok_stale and any("stale" in r.lower() or "policy" in r.lower()
                                for r in stale_reasons)
    audited = gov.store.load(prog.id)
    assert any(a["kind"] == "policy_regression" for a in audited.alerts)

    # ---- 9. evaluation completes the program; monitors stay honest -----------
    gov.start_milestone(gov.store.load(prog.id), "evaluate", cost_calls=5)
    (art / "held-out.json").write_text(json.dumps({"cases": 2, "passed": 2}),
                                       encoding="utf-8")
    done = gov.complete_milestone(gov.store.load(prog.id), "evaluate",
                                  result={"held_out_pass_rate": 0.86})
    final = gov.store.load(done.id)
    assert final.status == "completed"
    assert check_drift(final.metrics_history,
                       baseline_pass_rate=0.8) is None
    synthetic = [{"held_out_pass_rate": 0.8}, {"held_out_pass_rate": 0.8},
                 {"held_out_pass_rate": 0.1}]
    alarm = check_drift(synthetic, baseline_pass_rate=0.8)
    assert alarm is not None and alarm.severity == "critical"

    # Rollback to pre-work state stays available byte-exact.
    restored = gov.restore_checkpoint(final, cp1.seq)
    assert next(m.status for m in restored.milestones
                if m.id == "research") == "done"
    assert next(m.status for m in restored.milestones
                if m.id == "implement") == "pending"
    _ = cp2, aut_root, models_root, AUTONOMY_DIR
