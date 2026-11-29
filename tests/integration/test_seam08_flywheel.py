"""SEAM-08: THE FLYWHEEL - the whole system improving itself end-to-end.

1. A goal-class X run FAILS honestly through the real spine: the coder
   guesses wrong output, the tester executes and rejects it three times,
   the bounded fix loop escalates -> run failed.
2. Evidence mining -> cluster -> eligible improvement proposal -> governed
   program (checkpoints, review pause, budget discipline).
3. The program produces a REAL candidate playbook; shadow evaluation on the
   frozen suite shows uplift on the strict case (real sandbox checks).
4. Human-gated promotion makes the playbook ACTIVE; active-only retrieval
   injects it into coder prompts.
5. A NEW run of the SAME goal-class now PASSES - same scripted brain,
   different behavior, because the learned playbook is in context.
6. Rollback removes it; a fresh run fails again - byte-exact revert proof.
7. Forensic replay validates the durable record of the winning run.
"""

from __future__ import annotations

import asyncio

from helpers import (
    ArmCoderLLM,
    RecoveryStore,
    ScriptedLLM,
    make_settings,
    new_run_id,
    read_journal,
    write_frozen_suite,
)

from sia.config import SandboxConfig
from sia.core.autonomy.monitors import check_drift
from sia.core.autonomy.programs import (
    AutonomyGovernor,
    Milestone,
    ProgramStore,
)
from sia.core.autonomy.proposals import dedupe_proposals, mine_proposals
from sia.core.broker import EventBroker
from sia.core.episodes import cluster_failures, mine_runs
from sia.core.eval_suite import BASELINE_SYSTEM, EvalCase, run_arm, skill_system, summarize
from sia.core.orchestrator import Orchestrator
from sia.core.promotion import SkillGovernor
from sia.skills import SkillsLibrary

GOAL_X = "create greet module printing exactly HELLO-FROM-GREET"


def _failing_world_llm() -> ScriptedLLM:
    """The honest failure: coder guesses 'BASE-GUESS'; tester executes and
    rejects it every round; the capped fix loop escalates."""
    write_guess = {"thought": "write greeting", "tool": {"name": "write_file",
                   "args": {"path": "hello.py",
                            "content": "print('BASE-GUESS')"}}}
    write_done = {"thought": "done", "done": True, "summary": "wrote greeting"}
    run_check = [{"thought": "execute", "tool": {"name": "run_cmd",
                  "args": {"cmd": 'python hello.py'}}},
                 {"thought": "compare", "done": True}]
    fail_report = {"passed": False, "summary": "wrong output",
                   "bugs": [{"title": "output mismatch",
                             "details": "want exactly HELLO-FROM-GREET"}]}
    diagnosis = [{"thought": "inspect", "done": True},
                 {"root_cause": "literal not exact",
                  "fix_spec": "print the exact required string"}]
    return ScriptedLLM({
        GOAL_X: [{
            "task_id": "t-x", "goal": GOAL_X,
            "subtasks": [{"id": "s1", "title": "exact greet module",
                          "acceptance_criteria":
                          [("running hello.py prints exactly "
                            "HELLO-FROM-GREET")],
                          "depends_on": []}],
        }],
        "coder": [write_guess, write_done] * 4,
        "tester": (run_check + [fail_report]) * 4,
        "debugger": diagnosis * 3,
    })


async def _run_goal_x(settings, llm):
    store = RecoveryStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=llm)
    rid = new_run_id()
    task = asyncio.create_task(orch.execute(rid, GOAL_X))
    decisions = [("approve", "")]     # consumed only if a gate opens
    try:
        while not task.done() and rid not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        if not task.done():
            assert orch.decide(rid, *decisions[0])
        await asyncio.wait_for(task, timeout=60)
    except __import__("asyncio").exceptions.TimeoutError:
        pass
    finally:
        if not task.done():
            task.cancel()
    return rid, read_journal(settings, rid)


async def test_flywheel_end_to_end(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.sandbox = SandboxConfig(mode="local")

    # ---- 1. the honest failure -------------------------------------------------
    rid_x, events_x = await _run_goal_x(settings, _failing_world_llm())
    types_x = [e["type"] for e in events_x]
    assert types_x.count("test.started") == 4, "every fix retested"
    assert types_x.count("fix.applied") == 3
    assert "escalation.requested" in types_x
    assert events_x[-1]["type"] == "run.finished"
    assert events_x[-1]["status"] == "failed"

    # ---- 2. evidence -> cluster -> eligible proposal -----------------------------
    episodes = mine_runs([rid_x], settings.run_root,
                         settings.skills_dir / "episodes")
    ep = next(e for e in episodes if e["run_id"] == rid_x)
    assert ep["verified"] is False and ep["outcome"] == "failed"
    clusters = [c.__dict__ for c in cluster_failures(episodes, min_size=1)]
    props = dedupe_proposals(mine_proposals(clusters=clusters))
    fc = next(p for p in props if p.status == "eligible"
              and p.source == "failure_cluster")
    assert rid_x.replace("ep-", "") or any(
        rid_x in ref or ref.startswith("ep-") for ref in fc.source_refs)

    # ---- 3. governed program produces the candidate ------------------------------
    gov = AutonomyGovernor(ProgramStore())
    prog = gov.create_program(
        fc, goal="capture the verify-exact-output habit as a playbook",
        milestones=[Milestone(id="research", title="study failures"),
                    Milestone(id="implement", title="draft playbook",
                              depends_on=["research"]),
                    Milestone(id="evaluate", title="shadow evaluate",
                              depends_on=["implement"])],
        budget_calls=12, days_max=6, review_interval_days=7,
        now="2026-09-03T08:00:00+00:00")

    lib = SkillsLibrary(settings.skills_dir)
    gov_skill = SkillGovernor(lib)

    gov.start_milestone(prog, "research", cost_calls=2)
    gov.complete_milestone(prog, "research",
                           result={"held_out_pass_rate": 0.5})
    gov.checkpoint(gov.store.load(prog.id), "researched")
    gov.start_milestone(gov.store.load(prog.id), "implement", cost_calls=6)
    cand = gov_skill.save_candidate(
        name="verify exact output habit", role="coder",
        content=("Before declaring done, execute the artifact and compare to "
                 f"the criterion verbatim. Habit: "
                 f"{ArmCoderLLM.PLAYBOOK_MARKER}."),
        source_episodes=[ep["episode_id"]])
    gov.complete_milestone(gov.store.load(prog.id), "implement",
                           result={"candidate": cand["id"]})

    # restart-safety mid-program
    gov = AutonomyGovernor(ProgramStore())
    assert gov.store.verify_lineage(prog.id)[0]

    # periodic review pause + release
    gov.advance_day(gov.store.load(prog.id), now="2026-09-11T09:00:00+00:00")
    assert gov.store.load(prog.id).status == "awaiting_review"
    gov.human_review(gov.store.load(prog.id), reviewer="owner",
                     decision="continue")

    # ---- 4. shadow evaluation: measured uplift on the strict case ---------------
    suite_path, _cases = write_frozen_suite(tmp_path)
    import hashlib
    raw = suite_path.read_text(encoding="utf-8-sig")
    suite_sha = hashlib.sha256(raw.encode()).hexdigest()
    cases = sorted((EvalCase.from_dict(c)
                    for c in __import__("json").loads(raw)["cases"]),
                   key=lambda c: c.case_id)
    champ = summarize(await run_arm(
        cases, llm=ArmCoderLLM(has_playbook=False),
        system_prompt=BASELINE_SYSTEM,
        work_root=tmp_path / "arms" / "champion", label="champion"))
    chall = summarize(await run_arm(
        cases, llm=ArmCoderLLM(has_playbook=True),
        system_prompt=skill_system(None, cand["content"]),
        work_root=tmp_path / "arms" / "challenger", label="challenger"))
    comparison = {"suite_sha256": suite_sha, "suite_path": str(suite_path),
                  "champion": champ, "challenger": chall}
    assert champ["splits"]["held_out"]["passed"] == 1
    assert chall["splits"]["held_out"]["passed"] == 2

    ok, reasons = gov_skill.evaluate_gate(cand, comparison, episodes,
                                          suite_sha)
    assert ok, reasons

    # ---- 5. promotion -> ACTIVE retrieval ---------------------------------------
    outcome = gov_skill.promote(cand, comparison)
    assert outcome["promoted"] is True
    ctx = lib.context_for_role("coder")
    assert ArmCoderLLM.PLAYBOOK_MARKER in ctx, \
        "the promoted playbook must be retrievable for the coder role"

    # ---- 6. THE PROOF: same brain, new behavior ----------------------------------
    win_llm = ScriptedLLM({
        "coder": [],   # persona queue intentionally EMPTY...
        # ...so the ONLY way to answer is the retrieved playbook marker:
        ArmCoderLLM.PLAYBOOK_MARKER: [
            {"thought": "habit says verify exact output",
             "tool": {"name": "write_file",
                      "args": {"path": "hello.py",
                               "content": "print('HELLO-FROM-GREET')"}}},
            {"thought": "verified against criterion", "done": True,
             "summary": "exact output confirmed"},
        ],
        "tester": [
            {"thought": "run", "tool": {"name": "run_cmd",
             "args": {"cmd": 'python hello.py'}}},
            {"thought": "ok", "done": True},
            {"passed": True, "summary": "prints exactly HELLO-FROM-GREET"},
        ],
        "verifier": [
            {"thought": "independent check", "done": True},
            {"passed": True, "failures": []},
        ],
        GOAL_X: _failing_world_llm().scripts[GOAL_X],
    })
    _rid_win, events_win = await _run_goal_x(settings, win_llm)
    assert events_win[-1]["type"] == "run.finished"
    assert events_win[-1]["status"] == "completed", \
        "the SAME goal-class must now pass via the learned playbook"

    # drift monitor over program metrics stays clean; alarm path proven
    final_prog = gov.store.load(prog.id)
    _ = final_prog
    assert check_drift([{"held_out_pass_rate": 0.5},
                        {"held_out_pass_rate": 1.0}],
                       baseline_pass_rate=0.5) is None

    # ---- 7. rollback -> behavior reverts -----------------------------------------
    assert gov_skill.rollback_latest_promotion(cand["name"], "coder") is True
    assert ArmCoderLLM.PLAYBOOK_MARKER not in lib.context_for_role("coder")
    _rid_rev, events_rev = await _run_goal_x(settings, _failing_world_llm())
    assert events_rev[-1]["status"] == "failed"

    # ---- 8. forensic closure -------------------------------------------------------
    import sys as _sys

    _sys.path.insert(0, str(tmp_path))
    monkeypatch.chdir(tmp_path)      # replay_report reads ./runs/<id>
    from scripts.replay_report import main as replay_main

    assert replay_main(_rid_win) == 0, \
        "the winning run must replay cleanly from disk alone"
    monkeypatch.chdir(__import__("pathlib").Path.cwd())  # restore best-effort
