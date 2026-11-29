"""Integration tests for the Postgres-backed Store.

Skips automatically when no PostgreSQL is reachable.
Start one with: docker compose up -d db
"""

import os

import pytest

from sia.core.store import Store
from sia.schemas import Envelope, new_id


async def _connect() -> Store:
    dsn = os.environ.get("SIA_DATABASE_URL", "postgresql://sia:sia@localhost:5434/sia")
    return await Store.create(dsn)


async def test_run_and_message_crud():
    try:
        store = await _connect()
    except RuntimeError:
        pytest.skip("PostgreSQL not reachable (docker compose up -d db)")

    run_id = new_id("run")
    try:
        await store.create_run(run_id, goal="build thing")
        run = await store.get_run(run_id)
        assert run is not None
        assert run["status"] == "created"
        assert run["goal"] == "build thing"

        await store.add_message(
            Envelope(sender="planner", recipient="coder", type="subtask.assign",
                     payload={"title": "x"}, task_id="t1"),
            run_id=run_id,
        )
        await store.add_message(
            Envelope(sender="coder", recipient="router", type="subtask.done",
                     payload={"ok": True}, subtask_id="s1"),
            run_id=run_id,
        )
        msgs = await store.list_messages(run_id)
        assert [m.type for m in msgs] == ["subtask.assign", "subtask.done"]
        assert msgs[0].payload == {"title": "x"}
        assert msgs[0].task_id == "t1"

        await store.set_run_status(run_id, "completed")
        assert (await store.get_run(run_id))["status"] == "completed"

        metrics = await store.get_metrics()
        assert metrics["total_runs"] >= 1
        assert metrics["by_status"].get("completed", 0) >= 1
        assert isinstance(metrics["avg_duration_seconds"], (int, float))
        assert any(r["id"] == run_id for r in metrics["recent"])
    finally:
        await store._pool.execute("DELETE FROM messages WHERE run_id = $1", run_id)
        await store._pool.execute("DELETE FROM runs WHERE id = $1", run_id)
        await store.close()
