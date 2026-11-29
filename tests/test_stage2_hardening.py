"""Stage 2 hardening tests: circuit breaker, clarification flow, watchdog, retention."""

import asyncio
import os
import time
from datetime import UTC, datetime

import pytest
from tests.fakes import FakeLLM
from tests.test_llm_client import Answer, _client_with
from tests.test_orchestrator_e2e import (
    _coder_build_actions,
    _plan,
    _settings,
)

from sia.core.breaker import CircuitOpenError, DurableCircuitBreaker

# -- circuit breaker -----------------------------------------------------------

async def test_breaker_opens_after_threshold_and_blocks():
    """With a real Store (Postgres) - skipped when DB is down."""
    from sia.core.store import Store

    try:
        store = await Store.create(
            os.environ.get("SIA_DATABASE_URL", "postgresql://sia:sia@localhost:5434/sia")
        )
    except RuntimeError:
        pytest.skip("PostgreSQL not reachable")

    breaker = DurableCircuitBreaker(store, failures_threshold=3, cooldown_seconds=60)
    try:
        for _ in range(3):
            await breaker.record_failure("zen-test")
        with pytest.raises(CircuitOpenError):
            await breaker.before_call("zen-test")
        await breaker.record_success("zen-test")
        await breaker.before_call("zen-test")  # closed again - no raise
    finally:
        await store.close()


async def test_client_records_breaker_transitions(monkeypatch):
    class RecordingBreaker:
        def __init__(self):
            self.calls = []

        async def before_call(self, provider):
            self.calls.append(("before", provider))

        async def record_success(self, provider):
            self.calls.append(("success", provider))

        async def record_failure(self, provider):
            self.calls.append(("failure", provider))

    raw_ok = '{"value": 1, "label": "ok"}'
    client, _calls = _client_with(monkeypatch, [raw_ok])
    breaker = RecordingBreaker()
    client.breaker = breaker

    await client.complete_structured(Answer, [])

    actions = [a for a, _p in breaker.calls]
    assert actions == ["before", "success"]


# -- clarification workflow ------------------------------------------------------

async def test_clarification_flow_parks_and_resumes_planning(tmp_path):
    llm = FakeLLM(
        [
            {"needs_clarification": True, "questions": ["Which output format?"]},
            _plan({"title": "hello", "acceptance_criteria": ["prints Hello"]}),
            *_coder_build_actions("print('Hello')"),
            {"thought": "check", "done": True},
            {"passed": True, "summary": "ok"},
            {"thought": "verify", "done": True},
            {"passed": True, "failures": []},
        ]
    )
    store, events, run_id = await _execute_clarify(
        tmp_path,
        llm,
        [("clarify", "plain text output is fine"), ("approve", "")],
    )

    assert store.runs[run_id]["status"] == "completed"
    types = [e["type"] for e in events]
    assert "clarification.requested" in types
    assert "clarification.answered" in types


def test_clarification_check_defaults_clean():
    from sia.agents.planner import ClarificationCheck

    c = ClarificationCheck()
    assert c.needs_clarification is False and c.questions == []


# -- watchdog pause decision -------------------------------------------------------

def test_watchdog_pause_on_stale_heartbeat():
    """Pure decision check mirroring the watchdog loop body."""
    settings = _settings_for_watchdog()
    threshold = settings.limits.watchdog_stale_seconds

    fresh_age = 30
    stale_age = threshold + 60

    def should_pause(age_seconds: int) -> bool:
        return age_seconds > threshold

    assert not should_pause(fresh_age)
    assert should_pause(stale_age)


def _settings_for_watchdog():
    from sia.config import Settings

    return Settings()


# -- retention ---------------------------------------------------------------------

def test_retention_prunes_heavy_dirs_keeps_events(tmp_path):
    from scripts.prune_runs import find_stale, prune_run

    run_root = tmp_path / "runs"
    run_dir = run_root / "old"
    (run_dir / "workspace").mkdir(parents=True)
    (run_dir / "workspace" / "f.txt").write_text("x", encoding="utf-8")
    (run_dir / "events.jsonl").write_text('{"seq":1}', encoding="utf-8")

    old = time.time() - 40 * 86400
    os.utime(run_dir / "events.jsonl", (old, old))

    stale = find_stale(run_root, keep_days=14)
    assert run_dir in stale

    removed = prune_run(run_dir, purge_events=False)
    assert any(r.startswith("workspace") for r in removed)
    assert not (run_dir / "workspace").exists()
    assert (run_dir / "events.jsonl").exists(), "events kept unless purge_events"


def test_retention_fresh_runs_untouched(tmp_path):
    from scripts.prune_runs import find_stale

    run_root = tmp_path / "runs"
    fresh = run_root / "fresh"
    fresh.mkdir(parents=True)
    (fresh / "events.jsonl").write_text('{"seq":1}', encoding="utf-8")

    assert find_stale(run_root, keep_days=14) == []


# -- helpers ------------------------------------------------------------------------

async def _execute_clarify(
    tmp_path,
    llm: FakeLLM,
    decisions: list[tuple[str, str]],
) -> tuple:
    """Drive every gate (clarification first, then approval) like a WS client."""
    from tests.fakes import FakeStore

    from sia.core.broker import EventBroker
    from sia.core.orchestrator import Orchestrator

    settings = _settings(tmp_path)
    store = FakeStore()
    broker = EventBroker()
    orch = Orchestrator(settings, store, broker, llm=llm)
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-cl"
    queue = broker.subscribe(run_id)

    task = asyncio.create_task(orch.execute(run_id, "ambiguous goal", allow_clarification=True))
    try:
        for action, feedback in decisions:
            while not task.done() and run_id not in orch.runs_awaiting_approval:
                await asyncio.sleep(0.01)
            if not task.done():
                assert orch.decide(run_id, action, feedback), "decision not accepted"
        await asyncio.wait_for(task, timeout=60)
    finally:
        if not task.done():
            task.cancel()

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return store, events, run_id
