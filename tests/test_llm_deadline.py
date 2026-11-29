"""Regression tests for the zombie-run incident (2026-08-23).

A provider call hung far past its configured deadline and past the watchdog's
stale-heartbeat threshold, leaving runs frozen at 'running' with an empty
client feed. These tests pin both safety nets:

  1. wall-clock deadline enforcement around every provider attempt
  2. an immortal watchdog tick that pauses stale runs and survives store errors
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.fakes import FakeLLM, FakeStore

from sia.config import load_settings
from sia.core.broker import EventBroker
from sia.core.orchestrator import Orchestrator
from sia.llm.client import ErrorClass, LLMClient, LLMError, classify_provider_error
from sia.schemas import ChatMessage


async def _hung_server():
    """TCP server that accepts connections and never responds."""

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}/v1"


async def test_hung_provider_hits_wall_clock_deadline():
    server, base_url = await _hung_server()
    try:
        settings = load_settings()
        settings.providers["zen"].base_url = base_url
        settings.limits.llm_timeout_seconds = 0.4
        settings.limits.llm_max_retries = 1
        settings.limits.llm_fallback_budget = 0

        traced: list[str] = []

        async def hook(event_type, **fields):
            traced.append(event_type)

        client = LLMClient(settings)
        client.trace_hook = hook

        started = time.monotonic()
        with pytest.raises(LLMError) as excinfo:
            await asyncio.wait_for(
                client.complete(
                    [ChatMessage(role="user", content="hi")],
                    role="default",
                ),
                timeout=15,
            )
        elapsed = time.monotonic() - started

        # Must fail cleanly well below the 2h+ zombie window...
        assert elapsed < 10, f"call hung for {elapsed:.1f}s despite deadline"
        # ...and be classified as a timeout so retry/fallback semantics apply.
        assert "timeout" in str(excinfo.value).lower()
        assert "llm.attempt_started" in traced
        assert "llm.retry" in traced
    finally:
        server.close()
        # Intentionally NOT awaiting wait_closed(): the fake handler sleeps
        # forever by design and modern Python waits for all handler tasks.
        # Closing the listener is enough; the loop tears down with the test.


def test_asyncio_timeout_classified_as_timeout():
    assert classify_provider_error(TimeoutError("deadline")) == (
        ErrorClass.TIMEOUT,
        None,
    )


class FlakyHeartbeatStore(FakeStore):
    """FakeStore plus heartbeat methods whose first read fails - proving the
    watchdog sweep survives store errors instead of dying silently."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.heartbeats: dict[str, tuple[str, datetime]] = {}

    def touch_heartbeat(self, run_id: str, phase: str) -> None:
        # Naive on purpose: simulates tz-naive rows from older store versions.
        self.heartbeats[run_id] = (
            phase,
            datetime.now(UTC).replace(tzinfo=None),
        )

    async def get_heartbeat(self, run_id: str):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("simulated transient store failure")
        return self.heartbeats[run_id]


async def test_watchdog_pauses_stale_run_and_survives_store_errors(tmp_path: Path):
    settings = load_settings()
    settings.run_root = tmp_path
    settings.limits.watchdog_stale_seconds = 600
    store = FlakyHeartbeatStore()
    orch = Orchestrator(settings, store, EventBroker(), llm=FakeLLM([]))

    run_id = "wd-zombie-001"
    await store.create_run(run_id, goal="g")
    store.runs[run_id]["status"] = "running"
    orch._tasks[run_id] = asyncio.create_task(asyncio.sleep(60))
    # Realistic stale heartbeat: aware UTC, well past watchdog_stale_seconds.
    store.touch_heartbeat(run_id, "coder")
    store.heartbeats[run_id] = (
        "coder",
        datetime.now(UTC) - timedelta(seconds=1200),
    )

    # Tick 1: store read raises internally -> sweep must NOT propagate.
    await asyncio.wait_for(orch._watchdog_tick(), timeout=5)
    assert store.runs[run_id]["status"] != "paused", "paused off a failed heartbeat read"

    # Tick 2: heartbeat readable and stale -> run paused + structured event.
    await asyncio.wait_for(orch._watchdog_tick(), timeout=5)
    assert store.runs[run_id]["status"] == "paused"
    assert orch._control(run_id)["paused"] is True
    log_path = tmp_path / run_id / "events.jsonl"
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["type"] == "watchdog.triggered" for e in events)

    # Tick 3+: naive timestamps must not crash the sweep (skipped defensively),
    # and already-paused runs stay paused without side effects.
    store.heartbeats[run_id] = (
        "coder",
        datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=1200),
    )
    await asyncio.wait_for(orch._watchdog_tick(), timeout=5)
    assert store.runs[run_id]["status"] == "paused"
