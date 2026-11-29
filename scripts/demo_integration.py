"""Cross-stage integration demonstration (PHASE_2_PLAN.md §15.3).

Runs the SEAM-08 flywheel end-to-end against production components with a
scripted LLM boundary, then hands the durable evidence to the protected
F007 evaluator:

  honest failure -> mining/cluster -> governed program -> measured shadow
  uplift -> approved promotion -> SAME goal-class now passes via active
  retrieval -> rollback reverts behavior -> forensic replay + evidence audit.

Usage:
    .venv\\Scripts\\python.exe scripts\\demo_integration.py
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "integration"))

from helpers import ArmCoderLLM, ScriptedLLM

from sia.config import SandboxConfig, Settings


def log(msg: str) -> None:
    print(f"[flywheel] {msg}", flush=True)


def require(cond: bool, msg: str) -> None:
    if not cond:
        print(f"[flywheel] FAILED: {msg}")
        raise SystemExit(1)


async def main() -> int:
    from test_seam08_flywheel import GOAL_X, _failing_world_llm, _run_goal_x

    from sia.core.autonomy.programs import AutonomyGovernor, Milestone, ProgramStore
    from sia.core.autonomy.proposals import dedupe_proposals, mine_proposals
    from sia.core.episodes import cluster_failures, mine_runs
    from sia.core.eval_suite import BASELINE_SYSTEM, EvalCase, run_arm, skill_system, summarize
    from sia.core.promotion import SkillGovernor
    from sia.skills import SkillsLibrary

    tmp = Path(tempfile.mkdtemp(prefix="sia-flywheel-"))
    settings = Settings()
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp / "runs"
    settings.skills_dir = tmp / "skills"

    # 1. honest failure of goal-class X through the real spine
    rid_x, events_x = await _run_goal_x(settings, _failing_world_llm())
    types_x = [e["type"] for e in events_x]
    require(events_x[-1].get("status") == "failed" and
            types_x.count("fix.applied") == 3 and
            "escalation.requested" in types_x,
            "goal-class X must fail honestly via the capped fix loop")
    log("step 1: goal-class X failed honestly "
        "(3 fixes retested, escalation recorded)")

    # 2. evidence -> cluster -> eligible proposal
    episodes = mine_runs([rid_x], settings.run_root,
                         settings.skills_dir / "episodes")
    clusters = [c.__dict__ for c in cluster_failures(episodes, min_size=1)]
    props = dedupe_proposals(mine_proposals(clusters=clusters))
    fc = next(p for p in props if p.status == "eligible"
              and p.source == "failure_cluster")
    ep = next(e for e in episodes if e["run_id"] == rid_x)
    log(f"step 2: mined {len(episodes)} episode(s); cluster size "
        f"{len(fc.source_refs)}; proposal '{fc.title[:48]}...'")

    # 3. governed program authors the candidate playbook
    gov = AutonomyGovernor(ProgramStore(root=tmp / "autonomy"))
    prog = gov.create_program(
        fc, goal="capture verify-exact-output habit",
        milestones=[Milestone(id="research", title="study failures"),
                    Milestone(id="implement", title="draft playbook",
                              depends_on=["research"]),
                    Milestone(id="evaluate", title="shadow evaluate",
                              depends_on=["implement"])],
        budget_calls=12, days_max=6, review_interval_days=7,
        now="2026-09-03T08:00:00+00:00")
    lib = SkillsLibrary(settings.skills_dir)
    skill_gov = SkillGovernor(lib)
    gov.start_milestone(prog, "research", cost_calls=2)
    gov.complete_milestone(prog, "research",
                           result={"held_out_pass_rate": 0.5})
    gov.checkpoint(gov.store.load(prog.id), "researched")
    gov.start_milestone(gov.store.load(prog.id), "implement", cost_calls=6)
    cand = skill_gov.save_candidate(
        name="verify exact output habit", role="coder",
        content=("Before declaring done, execute the artifact and compare to "
                 f"the criterion verbatim. Habit: "
                 f"{ArmCoderLLM.PLAYBOOK_MARKER}."),
        source_episodes=[ep["episode_id"]])
    gov.complete_milestone(gov.store.load(prog.id), "implement",
                           result={"candidate": cand["id"]})
    log(f"step 3: program {prog.id} drafted candidate '{cand['name']}' "
        f"citing the failed episode")

    # periodic review discipline
    gov.advance_day(gov.store.load(prog.id), now="2026-09-11T09:00:00+00:00")
    require(gov.store.load(prog.id).status == "awaiting_review",
            "program must self-pause for periodic review")
    gov.human_review(gov.store.load(prog.id), reviewer="owner",
                     decision="continue")
    log("step 4: review window elapsed -> self-paused -> resumed by 'owner'")

    # 4. shadow evaluation on the frozen micro-suite (real sandbox checks)
    suite_path = Path(__file__).resolve().parents[1] / "tests" / \
        "integration" / "_demo_suite.json"
    if not suite_path.exists():
        from helpers import write_frozen_suite

        suite_path, _ = write_frozen_suite(tmp)
    import hashlib
    import json as _json

    raw = suite_path.read_text(encoding="utf-8-sig")
    suite_sha = hashlib.sha256(raw.encode()).hexdigest()
    cases = sorted((EvalCase.from_dict(c)
                    for c in _json.loads(raw)["cases"]),
                   key=lambda c: c.case_id)
    champ = summarize(await run_arm(
        cases, llm=ArmCoderLLM(has_playbook=False),
        system_prompt=BASELINE_SYSTEM,
        work_root=tmp / "arms" / "champion", label="champion"))
    chall = summarize(await run_arm(
        cases, llm=ArmCoderLLM(has_playbook=True),
        system_prompt=skill_system(None, cand["content"]),
        work_root=tmp / "arms" / "challenger", label="challenger"))
    comparison = {"suite_sha256": suite_sha, "suite_path": str(suite_path),
                  "champion": champ, "challenger": chall}
    ok, reasons = skill_gov.evaluate_gate(cand, comparison, episodes,
                                          suite_sha)
    require(ok, f"deterministic gate refused: {reasons}")
    log(f"step 5: shadow uplift measured on frozen suite "
        f"(held-out {chall['splits']['held_out']['passed']}/"
        f"{chall['splits']['held_out']['cases']} vs base "
        f"{champ['splits']['held_out']['passed']})")

    # 5. promotion -> ACTIVE retrieval -> the same goal now PASSES
    outcome = skill_gov.promote(cand, comparison)
    require(outcome["promoted"], "promotion must succeed after gate")
    require(ArmCoderLLM.PLAYBOOK_MARKER in lib.context_for_role("coder"),
            "promoted playbook must be retrievable")
    _rid_win, events_win = await _run_goal_x(
        settings, ScriptedLLM({
            "coder": [],
            ArmCoderLLM.PLAYBOOK_MARKER: [
                {"thought": "habit: verify exact output",
                 "tool": {"name": "write_file",
                          "args": {"path": "hello.py",
                                   "content": "print('HELLO-FROM-GREET')"}}},
                {"thought": "verified", "done": True,
                 "summary": "exact output confirmed"}],
            "tester": [
                {"thought": "run", "tool": {"name": "run_cmd",
                 "args": {"cmd": 'python hello.py'}}},
                {"thought": "ok", "done": True},
                {"passed": True, "summary": "exact match"},
            ],
            "verifier": [
                {"thought": "check", "done": True},
                {"passed": True, "failures": []}],
            GOAL_X: _failing_world_llm().scripts[GOAL_X],
        }))
    require(events_win[-1].get("status") == "completed",
            "the SAME goal-class must pass via the learned playbook")
    log("step 6: fresh run of goal-class X COMPLETED - behavior changed via "
        "retrieved learning, not weights")

    # 6. rollback reverts behavior exactly
    require(skill_gov.rollback_latest_promotion(cand["name"], "coder"),
            "rollback must succeed")
    require(ArmCoderLLM.PLAYBOOK_MARKER not in lib.context_for_role("coder"),
            "rolled-back skill must leave retrieval")
    _rid_rev, events_rev = await _run_goal_x(settings,
                                             _failing_world_llm())
    require(events_rev[-1].get("status") == "failed",
            "after rollback the class fails again - byte-exact revert proof")
    log("step 7: rollback -> retrieval empty -> fresh run fails again")

    # 7. protected evidence audit over everything durable
    checker = Path(__file__).resolve().parents[1] / "evals" / "fixtures" / \
        "F007-integration-flywheel" / "workspace" / \
        "check_integration_evidence.py"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(checker), str(settings.run_root),
        str(settings.skills_dir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    tail = (out.decode().strip().splitlines() or [""])[-1] or err.decode()
    log(f"step 8: protected evidence audit -> exit {proc.returncode} ({tail})")
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
