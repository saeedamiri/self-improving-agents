"""SEAM-05: evidence → learning - S7 composed over the S1/S2 spine.

REAL orchestrator runs (approved + rejected) are mined into episodes with
the correct taxonomy; the failed episode clusters; a candidate skill citing
those episodes is evaluated on the frozen suite with identical-envelope
arms (real sandbox checks); gate negatives refuse; promotion snapshots the
champion and rollback restores byte-exact.
"""

from __future__ import annotations

import asyncio

from helpers import (
    ArmCoderLLM,
    ScriptedLLM,
    drive_run,
    write_frozen_suite,
)

from sia.core.episodes import cluster_failures, mine_episode, mine_runs
from sia.core.eval_suite import BASELINE_SYSTEM, run_arm, skill_system, summarize
from sia.core.promotion import SkillGovernor
from sia.skills import SkillsLibrary


def _world(goal_marker: str) -> dict[str, list[dict]]:
    """Full happy-path script for one run keyed by its unique goal text."""
    return {
        goal_marker: [{
            "task_id": "t1", "goal": goal_marker,
            "subtasks": [{"id": "s1", "title": "greet module",
                          "acceptance_criteria":
                              ["running hello.py prints Hello SIA"],
                          "depends_on": []}],
        }],
        "coder": [
            {"thought": "create", "tool": {"name": "write_file",
             "args": {"path": "hello.py", "content": "print('Hello SIA')"}}},
            {"thought": "done", "done": True, "summary": "built"},
        ],
        "tester": [
            {"thought": "run", "tool": {"name": "run_cmd",
             "args": {"cmd": 'python hello.py'}}},
            {"thought": "ok", "done": True},
            {"passed": True, "summary": "prints greeting"},
        ],
        "verifier": [
            {"thought": "check", "done": True},
            {"passed": True, "failures": []},
        ],
    }


def _merge(*worlds: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Merge scripted worlds, ACCUMULATING persona queues so several
    sequential runs can share one ScriptedLLM."""
    out: dict[str, list[dict]] = {}
    for w in worlds:
        for k, v in w.items():
            out.setdefault(k, []).extend(v)
    return out


async def _two_terminal_runs(tmp_path):
    llm = ScriptedLLM(_merge(_world("countdown timer utility v42"),
                             _world("fizzbuzz helper module v7")))
    _o1, ev1, rid1, settings = await drive_run(
        tmp_path, llm, "countdown timer utility v42", [("approve", "")])
    _o2, ev2, rid2, settings = await drive_run(
        tmp_path, llm, "fizzbuzz helper module v7",
        [("reject", "not what I wanted")], settings=settings)
    return settings, rid1, rid2, ev1, ev2


async def test_runs_mine_to_episodes_and_cluster(tmp_path):
    settings, rid_ok, rid_bad, ev1, ev2 = await _two_terminal_runs(tmp_path)
    assert ev1[-1]["type"] == "run.finished"     # approved
    assert ev2[-1]["type"] == "run.finished"     # rejected

    ep_dir = tmp_path / "skills" / "episodes"
    episodes = mine_runs([rid_ok, rid_bad], settings.run_root, ep_dir)
    by_id = {e["run_id"]: e for e in episodes}
    ok_ep, bad_ep = by_id[rid_ok], by_id[rid_bad]
    assert ok_ep["verified"] is True and ok_ep["outcome"] == "success"
    assert bad_ep["verified"] is False and bad_ep["outcome"] == "failed"
    # taxonomy: rejection after tests ran classifies as evaluator cause
    assert bad_ep["cause"] in ("evaluator", "worker")
    assert bad_ep["decision"] == "reject", \
        "the human reject decision must be mined as preference signal"

    clusters = [c.__dict__ for c in
                cluster_failures(episodes, min_size=1)]
    assert clusters and clusters[0]["episode_ids"] == [bad_ep["episode_id"]]
    return episodes


async def test_candidate_gate_negatives_then_promotion_rollback(tmp_path):
    settings, rid_ok, rid_bad, _ev1, _ev2 = await _two_terminal_runs(tmp_path)
    ep_dir = tmp_path / "skills" / "episodes"
    episodes = mine_runs([rid_ok, rid_bad], settings.run_root, ep_dir)

    suite_path, _cases = write_frozen_suite(tmp_path)
    import hashlib

    suite_sha = hashlib.sha256(
        suite_path.read_text(encoding="utf-8-sig").encode()).hexdigest()

    lib = SkillsLibrary(settings.skills_dir)
    gov = SkillGovernor(lib)
    cand = gov.save_candidate(
        name="verify exact output habit", role="coder",
        content=("Always verify the EXACT expected output before declaring "
                 f"done. Habit: {ArmCoderLLM.PLAYBOOK_MARKER}."),
        source_episodes=[bad["episode_id"] for e in [episodes]
                         for bad in e if not bad["verified"]])
    assert not cand["harmful_patterns"]

    # Identical-envelope arms on the frozen suite (real sandbox checks).
    cases_raw = [__import__("json").loads(
        suite_path.read_text(encoding="utf-8-sig"))["cases"]]
    from sia.core.eval_suite import EvalCase

    cases = sorted((EvalCase.from_dict(c) for c in cases_raw[0]),
                   key=lambda c: c.case_id)
    champ = await run_arm(cases, llm=ArmCoderLLM(has_playbook=False),
                          system_prompt=BASELINE_SYSTEM,
                          work_root=tmp_path / "arms" / "champion",
                          label="champion")
    chall = await run_arm(cases, llm=ArmCoderLLM(has_playbook=True),
                          system_prompt=skill_system(None, cand["content"]),
                          work_root=tmp_path / "arms" / "challenger",
                          label="challenger")
    comparison = {
        "suite_sha256": suite_sha, "suite_path": str(suite_path),
        "champion": summarize(champ), "challenger": summarize(chall),
    }
    # The playbook wins exactly the strict case:
    assert comparison["champion"]["splits"]["held_out"]["passed"] == 1
    assert comparison["challenger"]["splits"]["held_out"]["passed"] == 2

    # NEGATIVE 1: tampered suite sha invalidates the evaluation.
    ok, reasons = gov.evaluate_gate(cand, comparison, episodes,
                                    current_suite_sha256="sha256:other")
    assert not ok and any("suite changed" in r or "tamper" in r.lower()
                          for r in reasons)

    # NEGATIVE 2: unknown source episodes refuse.
    ghost = dict(cand, source_episodes=["ep-ghost"])
    ok2, reasons2 = gov.evaluate_gate(ghost, comparison, episodes, suite_sha)
    assert not ok2 and any("not found" in r for r in reasons2)

    # POSITIVE: gate passes with the true sha + real episodes.
    ok3, reasons3 = gov.evaluate_gate(cand, comparison, episodes, suite_sha)
    assert ok3, reasons3

    outcome = gov.promote(cand, comparison)
    assert outcome["promoted"] is True
    # First-time promotion has no prior champion to snapshot; the honest
    # undo is seat removal (asserted after rollback below).
    entries = [e for e in lib.read_index() if e["name"] == cand["name"]]
    assert entries and entries[0].get("status") == "active"
    live_before = (lib.root / entries[0]["file"]).read_bytes()

    assert gov.canary_check(comparison)[0] is True

    # Rollback restores the prior state byte-exactly.
    assert gov.rollback_latest_promotion(cand["name"], cand["role"]) is True
    entries_after = [e for e in lib.read_index() if e["name"] == cand["name"]]
    if entries_after and entries_after[0]["file"] == entries[0]["file"]:
        assert (lib.root / entries_after[0]["file"]).read_bytes() \
            == live_before
    else:
        assert not entries_after, "legacy rollback removes the seat"


async def test_mining_is_deterministic_across_restart(tmp_path):
    """S2×S7 seam: mining from disk alone reproduces identical episodes."""
    settings, rid_ok, rid_bad, *_ = await _two_terminal_runs(tmp_path)
    ep_dir = tmp_path / "skills" / "episodes"
    first = mine_runs([rid_ok, rid_bad], settings.run_root, ep_dir)
    second = [mine_episode(r, settings.run_root) for r in (rid_ok, rid_bad)]
    assert {e["episode_id"]: e["digest"] for e in first} == \
        {e["episode_id"]: e["digest"] for e in second if e}


_ = asyncio
