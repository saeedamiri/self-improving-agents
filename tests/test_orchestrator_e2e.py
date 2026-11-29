"""Full orchestrator pipeline tests: quality loop + human gate with scripted LLM."""

import asyncio
import sys
import uuid
from datetime import UTC, datetime

from tests.fakes import FakeLLM, FakeStore

from sia.config import SandboxConfig, Settings
from sia.core.broker import EventBroker
from sia.core.orchestrator import Orchestrator

Decision = tuple[str, str]


def _settings(tmp_path) -> Settings:
    s = Settings()
    s.sandbox = SandboxConfig(mode="local")
    s.run_root = tmp_path / "runs"
    s.skills_dir = tmp_path / "skills"
    return s


def _new_run_id() -> str:
    return f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def _plan(subtask_overrides: dict | None = None) -> dict:
    subtask = {
        "id": "s1",
        "title": "hello module",
        "acceptance_criteria": ["running hello.py prints Hello SIA"],
        "depends_on": [],
    }
    if subtask_overrides:
        subtask |= subtask_overrides
    return {"task_id": "t1", "goal": "make a hello app", "subtasks": [subtask]}


def _coder_build_actions(py_expr: str = "print('Hello SIA')") -> list[dict]:
    return [
        {"thought": "create file", "tool": {"name": "write_file", "args": {"path": "hello.py", "content": py_expr}}},
        {"thought": "verify", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
        {"thought": "done", "done": True, "summary": "hello.py written and runs"},
    ]


async def _execute(
    tmp_path,
    llm: FakeLLM,
    decisions: list[Decision],
) -> tuple[FakeStore, list[dict], str]:
    """Run execute() concurrently, resolving each human gate in order.

    Waits for an OPEN gate future (not a status string - the status stays
    'awaiting_approval' during rebuild rounds until it flips back to 'running').
    """
    store = FakeStore()
    broker = EventBroker()
    settings = _settings(tmp_path)
    orch = Orchestrator(settings, store, broker, llm=llm)
    run_id = _new_run_id()
    queue = broker.subscribe(run_id)

    task = asyncio.create_task(orch.execute(run_id, "make a hello app"))
    try:
        for action, feedback in decisions:
            while not task.done() and run_id not in orch.runs_awaiting_approval:
                await asyncio.sleep(0.01)
            if not task.done():
                assert orch.decide(run_id, action, feedback), "decision not accepted"
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()

    events: list[dict] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return store, events, run_id


async def test_learning_proposes_skill_after_approval(tmp_path):
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions(),
            {"thought": "check", "done": True},
            {"passed": True, "summary": "ok"},
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
            # learning phase after approval
            {
                "should_learn": True,
                "rationale": "simple flow worked; capture verification habit",
                "skills": [{
                    "name": "Run before done",
                    "role": "coder",
                    "tags": ["verification"],
                    "content": "Always execute the script before declaring done.",
                }],
            },
        ]
    )
    store, events, run_id = await _execute(tmp_path, llm, [("approve", "")])

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert "skill.proposed" in types
    proposed = next(e for e in events if e["type"] == "skill.proposed")
    assert proposed["names"] == ["Run before done"]
    proposals = list((tmp_path / "skills" / "proposals").glob("*.json"))
    assert len(proposals) == 1


async def test_learning_disabled_skips_phase(tmp_path):
    settings = _settings(tmp_path)
    settings.learning_enabled = False
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions(),
            {"thought": "check", "done": True},
            {"passed": True, "summary": "ok"},
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    store = FakeStore()
    broker = EventBroker()
    orch = Orchestrator(settings, store, broker, llm=llm)
    run_id = _new_run_id()
    queue = broker.subscribe(run_id)

    task = asyncio.create_task(orch.execute(run_id, "goal"))
    try:
        while not task.done() and run_id not in orch.runs_awaiting_approval:
            await asyncio.sleep(0.01)
        assert orch.decide(run_id, "approve")
        await asyncio.wait_for(task, timeout=30)
    finally:
        if not task.done():
            task.cancel()

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    assert store.runs[run_id]["status"] == "completed"
    assert all(e["type"] != "skill.proposed" for e in events)
    assert all(e["type"] != "skill.none" for e in events)


async def test_approve_completes_run_and_deploys_dry_run(tmp_path):
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions(),
            {"thought": "run the script myself", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "output matches criteria", "done": True, "summary": "script prints Hello SIA"},
            {"passed": True, "summary": "all criteria verified"},
            {"thought": "checked output", "done": True, "summary": "criteria met"},
            {"passed": True, "failures": []},
        ]
    )
    store, events, run_id = await _execute(tmp_path, llm, [("approve", "")])

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert types.count("approval.requested") == 1
    assert "approval.received" in types
    assert "deploy.started" in types
    deploys = [e for e in events if e["type"] == "deploy.completed"]
    assert deploys and deploys[0]["mode"] == "dry_run" and "DRY RUN" in deploys[0]["message"]
    assert types[-1] == "run.finished"


async def test_reject_marks_run_rejected_without_deploy(tmp_path):
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions(),
            {"thought": "check", "done": True},
            {"passed": True, "summary": "ok"},
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    store, events, run_id = await _execute(tmp_path, llm, [("reject", "not what I wanted")])

    assert store.runs[run_id]["status"] == "rejected"
    types = [e["type"] for e in events]
    assert "deploy.started" not in types
    received = next(e for e in events if e["type"] == "approval.received")
    assert received["action"] == "reject"
    assert received["feedback"] == "not what I wanted"


async def test_improve_round_routes_feedback_and_regates(tmp_path):
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions(),
            # tester round 1 passes
            {"thought": "check", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "fine", "done": True},
            {"passed": True, "summary": "checks pass"},
            # verifier accepts -> gate 1
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
            # --- human requests changes ---
            # coder resumes with feedback (same session)
            {"thought": "apply feedback", "tool": {"name": "write_file", "args": {"path": "hello.py", "content": "print('Hello SIA v2')"}}},
            {"thought": "changed", "done": True, "summary": "updated per feedback"},
            # tester round on improved work
            {"thought": "re-run", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "good", "done": True},
            {"passed": True, "summary": "improved version verified"},
            # verifier round 2 -> gate 2
            {"thought": "accept", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    store, events, run_id = await _execute(
        tmp_path,
        llm,
        [("improve", "please bump the message to v2"), ("approve", "")],
    )

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert types.count("approval.requested") == 2
    assert "improvement.started" in types
    assert "fix.applied" not in types  # improve path is separate from bug-fix path
    hello = tmp_path / "runs" / run_id / "workspace" / "hello.py"
    assert "v2" in hello.read_text(encoding="utf-8")


async def test_improve_exhaustion_rejects(tmp_path):
    responses: list = [_plan(), *_coder_build_actions()]
    rounds_payloads = [
        {"thought": "check", "done": True},
        {"passed": True, "summary": "ok"},
        {"thought": "verify", "done": True},
        {"passed": True, "failures": []},
    ]
    responses += list(rounds_payloads)
    # max_improvement_rounds default = 2 -> gates at round 0,1 then exhaustion at round 2.
    # Each improve round consumes: coder resume + tester + verifier again.
    for _ in range(2):
        responses += [
            {"thought": "tweak", "done": True, "summary": "tweaked"},
            *rounds_payloads,
        ]
    llm = FakeLLM(responses)

    store, events, run_id = await _execute(
        tmp_path,
        llm,
        [("improve", "more"), ("improve", "even more"), ("improve", "one too many")],
    )

    assert store.runs[run_id]["status"] == "rejected"
    types = [e["type"] for e in events]
    assert types.count("approval.requested") == 3  # rounds 0,1,2
    assert "approval.exhausted" in types


async def test_fix_loop_routes_back_to_coder_then_gate(tmp_path):
    llm = FakeLLM(
        [
            _plan(),
            *_coder_build_actions("print('HELLO SIA')"),
            # tester round 1: finds the bug
            {"thought": "run and compare", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "case mismatch", "done": True},
            {
                "passed": False,
                "summary": "wrong casing",
                "bugs": [{"title": "wrong casing", "details": "expected Hello SIA"}],
            },
            # debugger diagnoses
            {"thought": "read the code", "tool": {"name": "read_file", "args": {"path": "hello.py"}}},
            {"thought": "found it", "done": True},
            {"root_cause": "uppercase literal", "fix_spec": "use 'Hello SIA'"},
            # coder fixes (same session)
            {"thought": "apply fix", "tool": {"name": "write_file", "args": {"path": "hello.py", "content": "print('Hello SIA')"}}},
            {"thought": "fixed", "done": True, "summary": "casing corrected"},
            # tester round 2 + verifier
            {"thought": "re-run", "tool": {"name": "run_cmd", "args": {"cmd": f'"{sys.executable}" hello.py'}}},
            {"thought": "correct", "done": True},
            {"passed": True, "summary": "matches now"},
            {"thought": "accept", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    store, events, run_id = await _execute(tmp_path, llm, [("approve", "")])

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert types.count("test.started") == 2
    assert "bug.found" in types
    assert "fix.proposed" in types
    assert "fix.applied" in types
    assert any(m["type"] == "fix.proposal" for m in store.messages)


async def test_loop_cap_exhaustion_escalates_after_retesting_final_fix(tmp_path):
    """New state machine: every fix is retested - the final one included.

    max_fixes=3 -> 4 test rounds (t1 fail f1, t2 fail f2, t3 fail f3,
    t4 fail -> escalate with a structured bundle instead of fixing again).
    """
    responses: list = [
        _plan({"title": "impossible task"}),
        {"thought": "attempted build", "done": True, "summary": "something exists"},
    ]
    for _round in range(3):  # three applied fixes
        responses += [
            {"thought": "checking", "done": True},                                        # tester action
            {"passed": False, "summary": "still broken", "bugs": [{"title": "broken"}]},  # tester report
            {"thought": "investigating", "done": True},                                   # debugger action
            {"root_cause": "unknown", "fix_spec": "try harder"},                          # FixProposal
            {"thought": "attempted", "done": True, "summary": "tried a fix"},             # coder resume
        ]
    # fourth test round still fails -> escalation, no fourth fix
    responses += [
        {"thought": "checking once more", "done": True},
        {"passed": False, "summary": "broken forever", "bugs": [{"title": "broken"}]},
    ]
    llm = FakeLLM(responses)

    store, events, run_id = await _execute(tmp_path, llm, [])

    assert store.runs[run_id]["status"] == "failed"
    types = [e["type"] for e in events]
    assert types.count("test.started") == 4   # every fix retested, plus initial + final
    assert types.count("fix.applied") == 3    # exactly max_fixes fixes
    escalations = [e for e in events if e["type"] == "escalation.requested"]
    assert escalations, "structured escalation bundle required"
    esc = escalations[0]
    assert esc["source"] == "tester"
    assert esc["fixes_used"] == 3
    assert esc["max_fixes"] == 3
    failure_events = [e for e in events if e["type"] == "run.failed"]
    assert failure_events and "still failing after" in failure_events[0]["error"]


async def test_researcher_skips_quality_loop_but_still_gated(tmp_path):
    llm = FakeLLM(
        [
            _plan({"assigned_role": "researcher", "title": "compare frameworks"}),
            {"thought": "searching", "tool": {"name": "web_search", "args": {"query": "python frameworks"}}},
            {"thought": "writing findings", "tool": {"name": "write_file", "args": {"path": "RESEARCH_fw.md", "content": "# Findings"}}},
            {"thought": "done", "done": True, "summary": "findings written"},
        ]
    )
    store, events, run_id = await _execute(tmp_path, llm, [("approve", "")])

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert "test.started" not in types
    assert "approval.requested" in types


async def test_planner_cycle_still_fails_cleanly(tmp_path):
    llm = FakeLLM(
        [
            {
                "task_id": "t1",
                "goal": "g",
                "subtasks": [
                    {"id": "a", "title": "a", "depends_on": ["b"]},
                    {"id": "b", "title": "b", "depends_on": ["a"]},
                ],
            }
        ]
    )
    store, _events, run_id = await _execute(tmp_path, llm, [])
    assert store.runs[run_id]["status"] == "failed"
