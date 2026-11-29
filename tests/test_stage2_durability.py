"""Stage 2 durability tests (Postgres-backed; skipped when DB unreachable).

Proves the Stage 2 exit gate: the run survives process restart, keeps ONE
authoritative state, cannot duplicate a recorded side effect, and approvals
bind across restarts.
"""

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

import pytest
from tests.fakes import FakeLLM
from tests.test_orchestrator_e2e import _plan

from sia.core.breaker import DurableCircuitBreaker  # noqa: F401 - exercised indirectly
from sia.core.broker import EventBroker


async def _real_store():
    from sia.core.store import Store

    return await Store.create(
        os.environ.get("SIA_DATABASE_URL", "postgresql://sia:sia@localhost:5434/sia")
    )


def _skip_if_no_db(store_exc: Exception | None):
    if store_exc is not None:
        pytest.skip(f"PostgreSQL not reachable: {store_exc}")


class HardCrash(BaseException):
    """Simulates abrupt process death - bypasses 'except Exception' handlers."""


class CrashAfterFixApplied(FakeLLM):
    """Scripted LLM that hard-crashes once the fix.applied event is observed."""

    def __init__(self, inner: FakeLLM):
        super().__init__([])
        self._inner = inner
        self.crash_armed = False

    async def complete_structured(self, schema, messages, **kw):
        if self.crash_armed:
            raise HardCrash("simulated process kill right after the side effect")
        return await self._inner.complete_structured(schema, messages, **kw)


def _events(run_root: Path, run_id: str) -> list[dict]:
    path = run_root / run_id / "events.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]


async def test_crash_injection_mid_quality_loop_resume_after_restart_without_duplication(tmp_path):
    pytest.importorskip("asyncpg")
    store_exc = None
    store = None
    try:
        store = await _real_store()
    except RuntimeError as err:
        store_exc = err
    _skip_if_no_db(store_exc)
    assert store is not None

    from sia.config import SandboxConfig, Settings
    from sia.core.orchestrator import Orchestrator

    settings = Settings()
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"

    # ---- Generation 1: build -> test fail -> diagnose -> FIX APPLIED -> CRASH
    inner = FakeLLM(
        [
            _plan(),
            {"thought": "quick build", "done": True, "summary": "built"},
            {"thought": "check", "done": True},
            {"passed": False, "summary": "broken", "bugs": [{"title": "broken"}]},
            {"thought": "diagnose", "done": True},
            {"root_cause": "rc", "fix_spec": "apply the known fix"},
            {"thought": "apply fix",
             "tool": {"name": "write_file",
                      "args": {"path": "out.txt", "content": "fixed-v1"}}},
            {"thought": "applied", "done": True, "summary": "fix applied"},
        ]
    )
    crashing = CrashAfterFixApplied(inner)

    class BrokerWithCrash(EventBroker):
        def __init__(self, trigger: CrashAfterFixApplied):
            super().__init__()
            self.trigger = trigger

        async def publish(self, run_id: str, event: dict) -> None:
            if event["type"] == "fix.applied":
                self.trigger.crash_armed = True
            await super().publish(run_id, event)

    orch1 = Orchestrator(
        settings, store, BrokerWithCrash(crashing), llm=crashing,
    )
    run_id = f"dur-crash-001-{uuid.uuid4().hex[:8]}"
    task1 = asyncio.create_task(orch1.execute(run_id, "goal"))
    while not task1.done() and not crashing.crash_armed:
        await asyncio.sleep(0.01)
    assert crashing.crash_armed, "never reached fix.applied before finishing"

    # Adaptation (builder, 2026-08-24): since Stage 4, subtask execution flows
    # through DAGScheduler task boundaries, so unwinding to the finally-block
    # takes a few event-loop hops. Await the dying run before asserting on the
    # persisted status. HardCrash deliberately derives from BaseException to
    # bypass except-handlers, so it surfaces here after finalize has run -
    # exactly as it did before Stage 4. Crash SEMANTICS unchanged.
    try:
        await asyncio.wait_for(task1, timeout=10)
    except HardCrash:
        pass

    # HARD CRASH semantics: the dying process's finally-block persists
    # 'failed' with full evidence (best a graceful interpreter can do); the
    # durable mid-flight artifacts prove exactly where it stopped.
    row = await store.get_run(run_id)
    assert row["status"] == "failed"
    side_effect_file = settings.run_root / run_id / "workspace" / "out.txt"
    assert side_effect_file.read_text(encoding="utf-8") == "fixed-v1"

    # ---- restart: sweep orphans, expire leases, resume from durable plan
    await store.mark_orphaned_running("interrupted")
    expired = await store.expire_stale_attempts(older_than_minutes=0)
    assert expired >= 1
    gen2_responses = [
        {"thought": "verify existing state", "done": True,
         "summary": "fix already present on disk"},
        {"thought": "re-check", "done": True},
        {"passed": True, "summary": "green after restart"},
        {"thought": "accept", "done": True},
        {"passed": True, "failures": []},
        # learning phase after approval
        {"should_learn": False, "rationale": "nothing generalizable", "skills": []},
    ]
    orch2 = Orchestrator(settings, store, EventBroker(), llm=FakeLLM(gen2_responses))
    assert await orch2.resume_restarted(run_id)
    t2 = orch2._tasks.get(run_id)

    approved = False
    for _ in range(200):
        row = await store.get_run(run_id)
        if row["status"] == "awaiting_approval":
            # status flips BEFORE the future registers (patch/bundle work in
            # between) - poll briefly until the gate is actually decidable
            for _ in range(60):
                if run_id in orch2.runs_awaiting_approval or t2.done():
                    break
                await asyncio.sleep(0.05)
            if run_id in orch2.runs_awaiting_approval:
                assert orch2.decide(run_id, "approve")
                approved = True
                break
            continue
        if t2.done():
            break
        await asyncio.sleep(0.05)
    assert approved, f"gate never opened (last status={row['status']}, t2done={t2.done()})"

    for _ in range(300):
        row = await store.get_run(run_id)
        if row["status"] != "awaiting_approval":
            break
        await asyncio.sleep(0.1)
    assert row["status"] == "completed"

    # NO DUPLICATED SIDE EFFECT: exactly one subtask.completed across generations
    events = _events(settings.run_root, run_id)
    completes = [e for e in events if e["type"] == "subtask.completed"]
    assert len(completes) == 1

    attempts = await store._pool.fetch(
        "SELECT status FROM attempts WHERE run_id=$1 ORDER BY attempt_id", run_id
    )
    statuses = [a["status"] for a in attempts]
    # crash victim's lease expired (failed) somewhere in history; the latest
    # replacement attempt succeeded.
    assert "failed" in statuses
    assert statuses[-1] == "succeeded"

    # cleanup: the orphaned gen-1 task is still parked on its dead llm
    try:
        await task1
    except (HardCrash, asyncio.CancelledError, Exception):  # noqa: S110, BLE001 - cleanup best-effort
        pass
    await store.close()


async def test_approval_during_restart_recovers_from_store(tmp_path):
    pytest.importorskip("asyncpg")
    store_exc = None
    store = None
    try:
        store = await _real_store()
    except RuntimeError as err:
        store_exc = err
    _skip_if_no_db(store_exc)
    assert store is not None

    from sia.config import SandboxConfig, Settings
    from sia.core.orchestrator import Orchestrator

    settings = Settings()
    settings.sandbox = SandboxConfig(mode="local")
    settings.run_root = tmp_path / "runs"
    sys_path = sys.executable
    llm = FakeLLM(
        [
            _plan(),
            {"thought": "create", "tool": {"name": "write_file",
             "args": {"path": "hello.py", "content": "print('Hello SIA')"}}},
            {"thought": "run", "tool": {"name": "run_cmd",
             "args": {"cmd": f'"{sys_path}" hello.py'}}},
            {"thought": "done", "done": True, "summary": "built and ran"},
            {"thought": "check", "done": True},
            {"passed": True, "summary": "prints Hello SIA"},
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    orch1 = Orchestrator(settings, store, EventBroker(), llm=llm)
    run_id = f"dur-gate-001-{uuid.uuid4().hex[:8]}"
    task = asyncio.create_task(orch1.execute(run_id, "goal"))
    while not task.done() and run_id not in orch1.runs_awaiting_approval:
        await asyncio.sleep(0.01)
    assert run_id in orch1.runs_awaiting_approval
    # PROCESS DIES parked at the gate: abandon the pending task WITHOUT
    # cancelling - no finalize runs, so the durable state keeps
    # 'awaiting_approval' exactly as a killed process would leave it.

    orch2 = Orchestrator(settings, store, EventBroker(), llm=FakeLLM([]))
    assert await orch2.recover_gate(run_id, "approve")
    row = await store.get_run(run_id)
    assert row["status"] == "completed"

    events = _events(settings.run_root, run_id)
    recovered = [e for e in events if e.get("recovered")]
    assert recovered, "approval-during-restart must be recorded as recovered"

    # post-assertion cleanup: resolve the abandoned gen-1 future so its task
    # can finish; suppress whatever legacy status it writes afterwards.
    fut = orch1._decisions.get(run_id)
    if fut is not None and not fut.done():
        fut.set_result(("cancel", "post-test cleanup"))
    try:
        await asyncio.wait_for(task, timeout=10)
    except Exception:  # noqa: BLE001
        print("[durability] cleanup suppressed")


async def test_lease_expiry_marks_stale_attempts_failed():
    pytest.importorskip("asyncpg")
    store_exc = None
    store = None
    try:
        store = await _real_store()
    except RuntimeError as err:
        store_exc = err
    _skip_if_no_db(store_exc)
    assert store is not None

    run_id = "dur-lease-001"
    await store.create_run(run_id, goal="lease expiry probe")
    await store.upsert_work_order(run_id=run_id, work_order_id="w1",
                                  agent_instance="coder", title="t")
    attempt_id = await store.start_attempt(run_id=run_id, work_order_id="w1",
                                           agent_instance="coder")
    await store._pool.execute(
        "UPDATE attempts SET started_at = now() - interval '2 hours' "
        "WHERE run_id=$1 AND attempt_id=$2",
        run_id, attempt_id,
    )
    assert await store.expire_stale_attempts(older_than_minutes=30) >= 1
    row = await store._pool.fetchrow(
        "SELECT status FROM attempts WHERE run_id=$1 AND attempt_id=$2",
        run_id, attempt_id,
    )
    assert row["status"] == "failed"
