"""SEAM-02: durability across interruption - S2 composed over the S1 spine.

A "crash" is modeled by abandoning the live Orchestrator (its in-memory
decision future dies with it) and constructing a FRESH one over the same
stores. Asserts: append-only journals survive, orphaned gates recover,
pause/cancel honor cooperative checkpoints, concurrent runs don't corrupt
shared state.
"""

from __future__ import annotations

import asyncio

from helpers import (
    RecoveryStore,
    ScriptedLLM,
    event_types,
    make_settings,
    new_run_id,
    read_journal,
)

from sia.core.broker import EventBroker


def _world_llm() -> ScriptedLLM:
    """A full happy-path world script (plan â†’ coder â†’ tester â†’ verifier)."""
    return ScriptedLLM({
        "crash recovery probe": [{
            "task_id": "t1", "goal": "crash recovery probe",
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
    })


async def test_gate_orphaned_by_crash_recovers_from_journal_and_store(tmp_path):
    settings = make_settings(tmp_path)
    store = RecoveryStore()
    llm = _world_llm()

    from sia.core.orchestrator import Orchestrator

    orch1 = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = new_run_id()
    task = asyncio.create_task(orch1.execute(run_id, "crash recovery probe"))
    while not task.done() and run_id not in orch1.runs_awaiting_approval:
        await asyncio.sleep(0.01)
    assert not task.done(), "the run must be parked at the gate"
    # *** CRASH ***: abandon orch1 WITHOUT deciding - the in-memory future
    # dies with it; only durable state + journal remain.
    before = read_journal(settings, run_id)
    assert "approval.requested" in event_types(before)

    # Fresh process: a brand-new Orchestrator over the same stores.
    orch2 = Orchestrator(settings, store, EventBroker(), llm=_world_llm())
    ok = await orch2.recover_gate(run_id, "approve")
    assert ok, "the orphaned gate must be recoverable from durable state"
    after = read_journal(settings, run_id)

    # Append-only: nothing rewritten, exactly two events added.
    assert after[:len(before)] == before
    assert event_types(after)[-2:] == ["approval.received", "run.finished"]
    recovered = after[-2]
    assert recovered["action"] == "approve" and recovered["recovered"] is True

    # The abandoned predecessor never resolves its own future - reap it.
    task.cancel()


async def test_cancel_during_active_lane_stops_at_checkpoint(tmp_path):
    llm = _world_llm()
    settings = make_settings(tmp_path)
    store = RecoveryStore()
    from sia.core.orchestrator import Orchestrator

    orch = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = new_run_id()
    task = asyncio.create_task(orch.execute(run_id, "crash recovery probe"))
    try:
        while not task.done() and not event_types(
                read_journal(settings, run_id)):
            await asyncio.sleep(0.01)
        assert orch.cancel(run_id) is True
        await asyncio.wait_for(task, timeout=30)   # resolves gracefully
    finally:
        if not task.done():
            task.cancel()
    events = read_journal(settings, run_id)
    types = event_types(events)
    finished = events[-1]
    assert finished["type"] == "run.finished"
    assert finished.get("status") == "cancelled"
    assert types.count("approval.received") == 0, \
        "a cancelled run must not record an approval"


async def test_concurrent_runs_keep_independent_journals(tmp_path):
    """Two runs sharing one store/skills root must never cross-contaminate."""
    from sia.core.orchestrator import Orchestrator

    settings = make_settings(tmp_path)
    store = RecoveryStore()
    broker = EventBroker()
    llm_a, llm_b = _world_llm(), _world_llm()
    orch = Orchestrator(settings, store, broker, llm=None)  # unused placeholder
    _ = orch
    o_a = Orchestrator(settings, store, broker, llm=llm_a)
    o_b = Orchestrator(settings, store, broker, llm=llm_b)
    rid_a, rid_b = new_run_id(), new_run_id()
    t_a = asyncio.create_task(o_a.execute(rid_a, "crash recovery probe"))
    t_b = asyncio.create_task(o_b.execute(rid_b, "crash recovery probe"))
    try:
        for t, rid, o in ((t_a, rid_a, o_a), (t_b, rid_b, o_b)):
            while not t.done() and rid not in o.runs_awaiting_approval:
                await asyncio.sleep(0.01)
            if not t.done():
                assert o.decide(rid, "approve")
        await asyncio.wait_for(
            asyncio.gather(t_a, t_b, return_exceptions=True), timeout=60)
    finally:
        for t in (t_a, t_b):
            if not t.done():
                t.cancel()
    for rid in (rid_a, rid_b):
        ev = read_journal(settings, rid)
        seqs = [int(e["seq"]) for e in ev]
        assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
        assert ev[-1]["type"] == "run.finished"
        goals = {e.get("goal") for e in ev if e["type"] == "run.created"}
        assert goals == {"crash recovery probe"}
