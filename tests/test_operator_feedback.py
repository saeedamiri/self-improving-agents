"""Operator-feedback branch tests: pause acknowledgment, mid-step gating, list filter."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from tests.fakes import FakeLLM, FakeStore

from sia.agents.base import BaseAgent
from sia.config import load_settings
from sia.core.broker import EventBroker
from sia.core.orchestrator import Orchestrator
from sia.core.store import Store
from sia.schemas import ChatMessage
from sia.tools.result import ToolResult


class _StubTools:
    """Minimal executor stand-in returning deterministic failures."""

    async def execute(self, name: str, args: dict, **kwargs):
        return ToolResult.failure(name, "stub", args_echo=json.dumps(args))


async def test_agent_loop_pauses_between_steps_and_resumes():
    """The step_checkpoint hook must fire between action steps and be able to
    suspend the loop until released."""
    llm = FakeLLM(
        [
            {"thought": "run it", "tool": {"name": "run_cmd", "args": {"cmd": "true"}}},
            {"thought": "done", "done": True, "summary": "all done"},
        ]
    )
    events: list[str] = []

    async def emit(event_type, **payload):
        events.append(event_type)

    release = asyncio.Event()
    calls: list[int] = []

    async def gate(step: int) -> None:
        calls.append(step)
        if step >= 2:
            await release.wait()

    agent = BaseAgent(
        llm=llm,
        tools=_StubTools(),
        emitter=emit,
        max_steps=5,
        step_checkpoint=gate,
    )
    history = [ChatMessage(role="user", content="go")]
    task = asyncio.create_task(agent.run_loop(history))

    # Step 1 completes its gate; step 2 must block on the gate before deciding.
    for _ in range(50):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.02)
    assert calls == [1, 2], f"gate sequence wrong: {calls}"
    assert len(llm.calls) == 1, "step 2 decided before the gate released"
    assert events.count("agent.action") == 1

    release.set()
    result = await asyncio.wait_for(task, timeout=5)
    assert result == "all done"
    assert len(llm.calls) == 2


async def test_pause_acknowledges_immediately(tmp_path: Path):
    """An accepted pause writes status 'pausing' plus a pause.acknowledged event
    right away - before any cooperative checkpoint is reached."""
    settings = load_settings()
    settings.run_root = tmp_path
    store = FakeStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=FakeLLM([]))
    run_id = "pause-ack-001"
    await store.create_run(run_id, goal="g")
    orch._tasks[run_id] = asyncio.create_task(asyncio.sleep(60))  # simulate active run

    accepted = await orch.pause(run_id)
    assert accepted is True

    assert store.runs[run_id]["status"] == "pausing"
    log_path = tmp_path / run_id / "events.jsonl"
    assert log_path.exists(), "pause.acknowledged event missing from event log"
    last = json.loads(log_path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert last["type"] == "pause.acknowledged"


async def test_list_runs_filters_test_prefixes():
    class StubPool:
        def __init__(self):
            self.query = ""

        async def fetch(self, query, *args):
            self.query = query
            return []

    pool = StubPool()
    store = Store(pool=pool)
    rows = await store.list_runs()
    assert rows == []
    for prefix in ("dur-%", "live-%", "test-%"):
        assert f"NOT LIKE '{prefix}'" in pool.query, (
            f"list_runs does not exclude {prefix} runs"
        )
