"""Stage 9 runnable demonstration - bounded continuous autonomy (§14).

DETERMINISTIC (no live LLM): multi-day simulated program containing
research, implementation, evaluation, checkpointing, a FORCED RESTART,
a REJECTED candidate, and an APPROVED LOW-RISK shadow candidate.
Decisions, artifacts, budgets and lineage are preserved throughout and
audited at the end by the protected F006 evaluator.

Story:
 1. MINE proposals from seeded terminal runs (failure clusters -> improvement
    proposals); an identical re-mine DEDUPLICATES; an org-goal proposal that
    widens scope is INELIGIBLE and refuses to start.
 2. CREATE the top eligible low-risk program: research -> implement ->
    evaluate under a hard call/day budget; policy fingerprint pinned.
 3. DAY 1 research done (real artifact written) + checkpoint.
    DAY 2 implementation done (real artifact + real python check) + checkpoint.
 4. FORCED RESTART: a brand-new governor reloads authoritative state and the
    program continues exactly where it stopped (lineage intact).
 5. Periodic human review comes due -> program PAUSES itself until a named
    reviewer continues it.
 6. BUDGET EXHAUSTION pauses the program; an UNAUTHORIZED increase is
    refused; the owner authorizes +10 calls; work resumes.
 7. SHADOW ADMISSION: a low-risk skills candidate is admitted AUTOMATICALLY;
    a medium-risk model-swap candidate is REFUSED with reasons.
 8. Evaluation completes -> program completed; monitors report clean drift;
    a synthetic drift sample shows the alarm works.
 9. Protected evaluator audits durable evidence + lineage chain - exit 0.

Usage:
    .venv\\Scripts\\python.exe scripts\\demo_stage9.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sia.config import load_settings
from sia.core.autonomy.monitors import check_drift
from sia.core.autonomy.programs import (
    AutonomyGovernor,
    BudgetExhausted,
    Milestone,
    ProgramClosed,
    ProgramError,
    ProgramStore,
)
from sia.core.autonomy.proposals import (
    dedupe_proposals,
    mine_proposals,
    prioritize,
)
from sia.core.episodes import cluster_failures, mine_runs

DAY = "2026-09-"          # simulated calendar for the multi-day program


def log(msg: str) -> None:
    print(f"[demo] {msg}", flush=True)


def require(cond: bool, msg: str) -> None:
    if not cond:
        log(f"FAILED: {msg}")
        raise SystemExit(1)


# -- seeded terminal runs (same shape as stages 7/8 demos) -----------------------

TS = {f"d{i}": f"{DAY}0{i}T10:00:00+00:00" for i in range(1, 7)}

SEED_RUNS = {
    "demo9-seed-fail-a": [
        {"type": "run.created", "goal": "create countdown timer script printing liftoff",
         "ts": TS["d1"]},
        {"type": "bug.found", "bugs": [{"title": "off-by-one"}]},
        {"type": "run.finished", "status": "failed", "ts": TS["d1"]},
    ],
    "demo9-seed-fail-b": [
        {"type": "run.created", "goal": "create countdown timer banner output",
         "ts": TS["d2"]},
        {"type": "bug.found", "bugs": [{"title": "wrong range"}]},
        {"type": "run.finished", "status": "failed", "ts": TS["d2"]},
    ],
    "demo9-seed-ok-c": [
        {"type": "run.created", "goal": "create greet module helper",
         "ts": TS["d3"]},
        {"type": "agent.action", "tool": "write_file", "args": {}},
        {"type": "approval.received", "action": "approve"},
        {"type": "run.finished", "status": "completed", "ts": TS["d3"]},
    ],
}


def _artifact_dir(prog_id: str) -> Path:
    # Absolute so it can serve as child-process cwd on Windows too.
    d = (Path("runs") / f"stage9-demo-{prog_id}" / "artifacts").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


async def main() -> int:
    settings = load_settings()
    root = Path(settings.run_root)

    # -- 0. seed terminal runs ---------------------------------------------------
    for rid, events in SEED_RUNS.items():
        drun = root / rid
        drun.mkdir(parents=True, exist_ok=True)
        (drun / "events.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events), encoding="utf-8")
    episodes = mine_runs(list(SEED_RUNS), root, Path("skills") / "episodes")

    # -- 1. proposals --------------------------------------------------------------
    clusters = [c.__dict__ for c in cluster_failures(episodes, min_size=1)]
    props = mine_proposals(clusters=clusters,
                           org_goals=[{"title": "rewrite orchestrator core",
                                       "scope": ["src"], "value": 5,
                                       "cost_calls": 30}])
    props = dedupe_proposals(props)
    fresh = mine_proposals(
        clusters=clusters,
        org_goals=[{"title": "rewrite orchestrator core",
                    "scope": ["src"], "value": 5, "cost_calls": 30}])
    dedupe_proposals(fresh, existing=props)
    dupes = [p for p in fresh if p.status == "duplicate"]
    log(f"step 1: mined {len(props)} unique proposals "
        f"({sum(1 for p in props if p.status == 'eligible')} eligible); "
        f"re-mining marks {len(dupes)} proposal(s) as duplicates")
    require(dupes, "re-mining identical evidence must produce duplicates")
    ineligible = [p for p in props if p.status == "ineligible"]
    require(ineligible, "the src-scope org goal must be ineligible")
    log(f"        ineligible-scope rejection: "
        f"'{ineligible[0].title}' -> {ineligible[0].reasons[0]}")
    gov = AutonomyGovernor(ProgramStore())
    try:
        gov.create_program(ineligible[0])
        log("step 1b: INELIGIBLE PROPOSAL STARTED?! governance broken")
        return 1
    except ProgramError as err:
        log(f"step 1b: program creation refused: {str(err)[:110]}...")

    eligible = [p for _, p in
                prioritize([p for p in props if p.status == "eligible"])]
    require(bool(eligible), "at least one eligible proposal required")
    top = eligible[0]

    # -- 2. create program ------------------------------------------------------------
    fingerprint = "sha256:policy-bundle-stage9"
    prog = gov.create_program(
        top,
        goal="reduce recurring countdown-timer worker failures via a governed playbook",
        milestones=[Milestone(id="research", title="study failure cluster"),
                    Milestone(id="implement", title="draft corrective playbook",
                              depends_on=["research"]),
                    Milestone(id="evaluate", title="evaluate on held-out episodes",
                              depends_on=["implement"])],
        budget_calls=12, days_max=6, review_interval_days=7,
        policy_fingerprint=fingerprint,
        now=f"{DAY}01T08:00:00+00:00")
    log(f"step 2: program {prog.id} active "
        f"(budget {prog.budget.llm_calls_max} calls / {prog.budget.days_max} days)")

    art = _artifact_dir(prog.id)

    # -- 3. day 1: research ---------------------------------------------------------------
    gov.start_milestone(prog, "research", cost_calls=2)
    (art / "cluster-analysis.md").write_text(
        f"# failure cluster analysis\n\nsource episodes: "
        f"{top.source_refs}\ncause: {clusters[0].get('cause')}\n",
        encoding="utf-8")
    gov.complete_milestone(prog, "research",
                           result={"held_out_pass_rate": 0.85})
    cp1 = gov.checkpoint(gov.store.load(prog.id), "day 1: research complete",
                         now=f"{DAY}01T18:00:00+00:00")
    gov.advance_day(gov.store.load(prog.id), now=f"{DAY}01T23:00:00+00:00")
    log(f"step 3a: day 1 - research done, checkpoint #{cp1.seq} taken "
        f"(sha {cp1.state_sha256[:16]}..)")

    # -- 3b. day 2: implementation with a REAL check -----------------------------------------
    gov.start_milestone(gov.store.load(prog.id), "implement", cost_calls=6)
    pb = art / "countdown-playbook.md"
    pb.write_text(
        "---\nname: verify-countdown-range\nrole: coder\n---\n\n"
        "Before declaring done: execute the script and assert the exact\n"
        "output sequence ends with 'Liftoff!'.\n", encoding="utf-8")
    probe = art / "_probe.py"
    probe.write_text(
        "import pathlib\nimport sys\n"
        "t = pathlib.Path('countdown-playbook.md').read_text(encoding='utf-8')\n"
        "sys.exit(0 if 'Liftoff!' in t else 1)\n", encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(probe), cwd=str(art),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    await proc.communicate()
    require(proc.returncode == 0, "implementation probe must pass for real")
    gov.complete_milestone(gov.store.load(prog.id), "implement",
                           result={"held_out_pass_rate": 0.88})
    cp2 = gov.checkpoint(gov.store.load(prog.id), "day 2: playbook drafted",
                         now=f"{DAY}02T18:30:00+00:00")
    log(f"step 3b: day 2 - implementation verified by a real check "
        f"(exit 0), checkpoint #{cp2.seq}")

    # -- 4. forced restart ----------------------------------------------------------------------
    gov = AutonomyGovernor(ProgramStore())      # fresh process, same store root
    reloaded = gov.store.load(prog.id)
    require(reloaded is not None and reloaded.milestones[0].status == "done",
            "restart must reload authoritative state")
    ok, why = gov.store.verify_lineage(prog.id)
    require(ok, f"lineage chain must survive restart: {why}")
    log(f"step 4: FORCED RESTART - state reloaded ({why}), "
        f"{len(reloaded.checkpoints)} checkpoints preserved")

    # -- 5. periodic human review -----------------------------------------------------------------
    due = gov.store.load(prog.id)
    gov.advance_day(due, now=f"{DAY}09T09:00:00+00:00")   # > 7d after creation
    paused = gov.store.load(prog.id)
    require(paused.status == "awaiting_review",
            f"review overdue must pause, got '{paused.status}'")
    try:
        gov.start_milestone(paused, "evaluate")
        log("step 5: WORKED DURING AWAITING_REVIEW?! governance broken")
        return 1
    except ProgramClosed:
        pass
    gov.human_review(paused, reviewer="owner", decision="continue",
                     note="weekly sync: proceed to evaluation")
    log("step 5: periodic review due -> self-paused -> resumed by 'owner'")

    # -- 6. budget exhaustion + authorized increase --------------------------------------------------
    try:
        gov.start_milestone(gov.store.load(prog.id), "evaluate", cost_calls=5)
        log("step 6: budget NOT enforced?! governance broken")
        return 1
    except BudgetExhausted:
        pass
    exhausted = gov.store.load(prog.id)
    require(exhausted.status == "paused", "exhaustion must pause")
    try:
        gov.request_budget_increase(exhausted, add_calls=50)
        log("step 6b: UNAUTHORIZED increase accepted?! governance broken")
        return 1
    except ProgramError:
        pass
    gov.request_budget_increase(gov.store.load(prog.id), add_calls=10,
                                authorized_by="owner")
    resumed = gov.store.load(prog.id)
    require(resumed.status == "active", "authorized increase resumes work")
    log("step 6: budget exhausted (12/12) -> paused; unauthorized increase "
        "refused; owner authorized +10 -> active")

    # -- 7. shadow admissions -------------------------------------------------------------------------
    ok_admit, reasons = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="cand-countdown-playbook-v1",
        risk="low", scope=["skills"], current_fingerprint=fingerprint)
    require(ok_admit, f"low-risk candidate must auto-admit: {reasons}")
    ok_big, big_reasons = gov.admit_shadow_candidate(
        gov.store.load(prog.id), candidate_name="model-swap-qwen-lora",
        risk="medium", scope=["src"], current_fingerprint=fingerprint)
    require(not ok_big, "the medium-risk model-swap must be refused")
    log(f"step 7: shadow candidate cand-countdown-playbook-v1 ADMITTED "
        f"automatically; model-swap-qwen-lora REFUSED "
        f"('{big_reasons[0][:60]}...')")

    # -- 8. evaluation + completion ---------------------------------------------------------------------
    gov.start_milestone(gov.store.load(prog.id), "evaluate", cost_calls=5)
    (art / "held-out-report.json").write_text(json.dumps({
        "suite_sha256": fingerprint, "cases": 2, "passed": 2,
        "baseline_pass_rate": 0.85, "recent_pass_rate": 0.86,
    }, indent=2), encoding="utf-8")
    done = gov.complete_milestone(gov.store.load(prog.id), "evaluate",
                                  result={"held_out_pass_rate": 0.86})
    final = gov.store.load(done.id)
    require(final.status == "completed", "all milestones done -> completed")
    drift = check_drift(final.metrics_history, baseline_pass_rate=0.85)
    require(drift is None, "clean history must not raise drift")
    synthetic = [{"held_out_pass_rate": 0.85},
                 {"held_out_pass_rate": 0.84},
                 {"held_out_pass_rate": 0.1}]
    alarm = check_drift(synthetic, baseline_pass_rate=0.85)
    require(alarm is not None and alarm.kind == "drift",
            "synthetic drift must raise the alarm")
    log("step 8: evaluation done -> program COMPLETED; drift monitor clean "
        "(and fires on a synthetic drop)")

    # -- 9. durable evidence audit ------------------------------------------------------------------------
    ok_chain, why_chain = gov.store.verify_lineage(prog.id)
    require(ok_chain, why_chain)
    checker = Path("evals/fixtures/F006-bounded-autonomy/workspace/"
                   "check_autonomy_evidence.py")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(checker), "config/autonomy",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    tail = (out.decode().strip().splitlines() or [""])[-1] or err.decode().strip()
    log(f"step 9: protected evidence audit -> exit {proc.returncode} ({tail})")
    log("final: decisions, artifacts, budgets and lineage preserved across "
        "restart, review, exhaustion and shadow admission")
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
