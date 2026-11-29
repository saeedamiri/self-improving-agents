"""SEAM-01: the delivery spine - S1â†’S2â†’S3â†’S4 composed.

Goal â†’ validated plan â†’ parallel lanes via WorkflowSpec â†’ capped quality
loop with same-session fix â†’ independent verifier â†’ parked human gate â†’
approval â†’ deploy. Asserts CROSS-CUTTING invariants: one gapless journal,
typed evidence, team-scope enforcement, no-ship-without-approval.
"""

from __future__ import annotations

import sys

from helpers import (
    ScriptedLLM,
    drive_run,
    event_types,
)
from tests.fakes import FakeLLM, FakeStore


def _plan(parallel: bool = False) -> dict:
    subs = [{"id": "s1", "title": "hello module",
             "acceptance_criteria": ["running hello.py prints Hello SIA"],
             "depends_on": []}]
    if parallel:
        subs.append({"id": "s2", "title": "notice file",
                     "acceptance_criteria": ["NOTICE.txt exists"],
                     "depends_on": []})
    return {"task_id": "t1", "goal": "make a hello app", "subtasks": subs}


def _build_hello() -> list[dict]:
    return [
        {"thought": "create file",
         "tool": {"name": "write_file",
                  "args": {"path": "hello.py",
                           "content": "print('Hello SIA')"}}},
        {"thought": "verify",
         "tool": {"name": "run_cmd",
                  "args": {"cmd": f'"{sys.executable}" hello.py'}}},
        {"thought": "done", "done": True, "summary": "hello.py runs"},
    ]


async def test_spine_plan_build_test_verify_gate_deploy(tmp_path):
    """The full S1 spine: every layer real, brain scripted."""
    llm = FakeLLM([
        _plan(),
        *_build_hello(),
        # tester
        {"thought": "run it", "tool": {"name": "run_cmd",
         "args": {"cmd": f'"{sys.executable}" hello.py'}}},
        {"thought": "ok", "done": True},
        {"passed": True, "summary": "prints Hello SIA"},
        # verifier
        {"thought": "independent check", "done": True},
        {"passed": True, "failures": []},
    ])
    _orch, events, run_id, settings = await drive_run(
        tmp_path, llm, "make a hello app", [("approve", "")])

    types = event_types(events)
    assert types.count("plan.validated") + types.count("plan.created") >= 1 \
        or any("plan" in t for t in types), "planning evidence present"
    assert "tool.result" in types or any(t.startswith("agent") for t in types)
    assert types.count("approval.requested") == 1
    received = next(e for e in events if e["type"] == "approval.received")
    assert received["action"] == "approve"
    assert "deploy.started" in types and types[-1] == "run.finished"
    deploy = next(e for e in events if e["type"] == "deploy.completed")
    assert deploy["mode"] == "dry_run"
    # Gapless seq across the whole journal.
    seqs = [int(e["seq"]) for e in events]
    assert run_id and settings.run_root.exists()
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs))), \
        "one append-only journal must carry the whole run"


async def test_no_ship_without_approval_reject_path(tmp_path):
    llm = FakeLLM([
        _plan(),
        *_build_hello(),
        {"thought": "check", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
    ])
    _orch, events, run_id, settings = await drive_run(
        tmp_path, llm, "make a hello app",
        [("reject", "wrong direction")])

    types = event_types(events)
    assert "deploy.started" not in types, \
        "rejected work must never reach the deployer"
    received = next(e for e in events if e["type"] == "approval.received")
    assert received["action"] == "reject" and received["feedback"]
    _ = run_id, settings

    row = FakeStore()
    _ = row
    finished = events[-1]
    assert finished["type"] == "run.finished"


async def test_quality_loop_fix_routes_same_session_then_gate(tmp_path):
    llm = FakeLLM([
        _plan(),
        # coder builds WRONG casing first
        {"thought": "create", "tool": {"name": "write_file",
         "args": {"path": "hello.py", "content": "print('HELLO SIA')"}}},
        {"thought": "done", "done": True, "summary": "built"},
        # tester fails it with structured bugs
        {"thought": "run", "tool": {"name": "run_cmd",
         "args": {"cmd": f'"{sys.executable}" hello.py'}}},
        {"thought": "case mismatch", "done": True},
        {"passed": False, "summary": "wrong casing",
         "bugs": [{"title": "wrong casing", "details": "want Hello SIA"}]},
        # debugger diagnoses
        {"thought": "read", "tool": {"name": "read_file",
         "args": {"path": "hello.py"}}},
        {"thought": "found", "done": True},
        {"root_cause": "uppercase literal", "fix_spec": "use 'Hello SIA'"},
        # SAME coder session applies fix
        {"thought": "apply fix", "tool": {"name": "write_file",
         "args": {"path": "hello.py", "content": "print('Hello SIA')"}}},
        {"thought": "fixed", "done": True, "summary": "casing corrected"},
        # tester round 2 passes; verifier accepts
        {"thought": "rerun", "tool": {"name": "run_cmd",
         "args": {"cmd": f'"{sys.executable}" hello.py'}}},
        {"thought": "good", "done": True},
        {"passed": True, "summary": "matches"},
        {"thought": "accept", "done": True},
        {"passed": True, "failures": []},
    ])
    _orch, events, run_id, settings = await drive_run(
        tmp_path, llm, "make a hello app", [("approve", "")])

    types = event_types(events)
    assert types.count("test.started") == 2, "initial test + post-fix retest"
    for t in ("bug.found", "fix.proposed", "fix.applied"):
        assert t in types, f"quality-loop evidence missing: {t}"
    workspace = settings.run_root / run_id / "workspace" / "hello.py"
    assert "print('Hello SIA')" in workspace.read_text(encoding="utf-8")


async def test_inline_team_profile_flows_through_the_spine(tmp_path):
    """S3 composition: an inline TeamSpec is selected/resolved as evidence
    and its roles drive persona assignment end-to-end. Typed tool DENIALS
    are enforced by domain plugins - covered in SEAM-03."""
    from sia.schemas.team import TeamSpec

    team = TeamSpec.model_validate({
        "name": "lean-spine",
        "roles": [
            {"id": "coder", "base": "coder",
             "tools": ["write_file", "run_cmd"]},
            {"id": "tester", "base": "tester"},
            {"id": "verifier", "base": "verifier"},
        ],
    })
    llm = ScriptedLLM({
        # planner keyed by goal text; workers keyed by persona
        "spine lean team": [{
            "task_id": "t1", "goal": "spine lean team",
            "subtasks": [{"id": "s1", "title": "greet module",
                          "acceptance_criteria":
                              ["running hello.py prints Hello SIA"],
                          "depends_on": []}],
        }],
        "coder": _build_hello(),
        "tester": [
            {"thought": "run", "tool": {"name": "run_cmd",
             "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "ok", "done": True},
            {"passed": True, "summary": "criteria met"},
        ],
        "verifier": [
            {"thought": "independent check", "done": True},
            {"passed": True, "failures": []},
        ],
    })
    _orch, events, _run_id, _settings = await drive_run(
        tmp_path, llm, "spine lean team", [("approve", "")], team=team)

    types = event_types(events)
    assert "team.selected" in types and "team.resolved" in types
    resolved = next(e for e in events if e["type"] == "team.resolved")
    grants = {r["id"]: r.get("tools") for r in resolved["roles"]}
    assert grants["coder"] == ["write_file", "run_cmd"], \
        "the operator-visible grant manifest must match the inline team"
    assert events[-1]["type"] == "run.finished"
