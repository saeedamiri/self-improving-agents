"""Regression pin for a real bug found during WP-08 dogfooding
(2026-08-27): running SIA against its own repository stalled forever with
the whole server unresponsive. Root cause, confirmed by direct
investigation: Orchestrator._ingest_repository's copy walk (a) didn't
exclude this repo's own runtime output directories (runs/ - which grows
with every repo_path run against this same repo, media/ - recorded
videos), making the walk enormous and self-reinforcing, and (b) ran fully
synchronously with zero await points, blocking the entire asyncio event
loop - not just the run's own progress, but every concurrent HTTP request
- for the copy's whole duration."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from tests.fakes import FakeStore

from sia.config import Settings
from sia.core.broker import EventBroker
from sia.core.orchestrator import Orchestrator


def _make_orchestrator(allowed_root: Path) -> Orchestrator:
    """WP-20: ingestion is deny-by-default, so a test that ingests has to say
    what it permits - exactly as a real deployment does."""
    settings = Settings()
    settings.ingest.allowed_roots = [Path(allowed_root)]
    return Orchestrator(settings, FakeStore(), EventBroker())


def _seed_repo(root):
    # real source content, to be copied
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hi')\n")
    (root / "README.md").write_text("# demo\n")

    # exactly the runtime-output directories the bug left uncovered
    runs_dir = root / "runs" / "some-prior-run"
    runs_dir.mkdir(parents=True)
    (runs_dir / "events.jsonl").write_text("{}\n" * 500)

    media_dir = root / "media" / "tours"
    media_dir.mkdir(parents=True)
    (media_dir / "T1-quickstart.webm").write_bytes(b"\x00" * 1000)

    # already-excluded-before-the-fix dirs, for a clean before/after contrast
    (root / ".venv" / "lib").mkdir(parents=True)
    (root / ".venv" / "lib" / "x.py").write_text("junk\n")

    # newly-added exclusions from this fix
    (root / ".ruff_cache").mkdir()
    (root / ".ruff_cache" / "cache.bin").write_bytes(b"\x00" * 100)
    (root / ".mypy_cache").mkdir()
    (root / ".mypy_cache" / "cache.json").write_text("{}")


async def test_runs_and_media_excluded_from_ingestion(tmp_path):
    src = tmp_path / "src_repo"
    src.mkdir()
    _seed_repo(src)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    events: list[tuple[str, dict]] = []

    async def emit(event_type: str, **payload) -> None:
        events.append((event_type, payload))

    orch = _make_orchestrator(tmp_path)
    await orch._ingest_repository(str(src), workspace, emit)

    assert (workspace / "src" / "app.py").exists()
    assert (workspace / "README.md").exists()

    assert not (workspace / "runs").exists()
    assert not (workspace / "media").exists()
    assert not (workspace / ".ruff_cache").exists()
    assert not (workspace / ".mypy_cache").exists()
    assert not (workspace / ".venv").exists()


async def test_repo_loaded_file_count_excludes_ignored_dirs(tmp_path):
    src = tmp_path / "src_repo"
    src.mkdir()
    _seed_repo(src)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    events: list[tuple[str, dict]] = []

    async def emit(event_type: str, **payload) -> None:
        events.append((event_type, payload))

    orch = _make_orchestrator(tmp_path)
    await orch._ingest_repository(str(src), workspace, emit)

    loaded = next(payload for etype, payload in events if etype == "repo.loaded")
    # exactly src/app.py and README.md - none of the excluded-dir files
    assert loaded["files_copied"] == 2


async def test_ingestion_does_not_block_the_event_loop(tmp_path):
    """The actual production-impact half of the bug: the copy used to run
    with zero await points, so nothing else could make progress while it
    ran. Prove a concurrent coroutine keeps getting scheduled DURING
    ingestion, by having it tick a counter on an interval throughout."""
    src = tmp_path / "src_repo"
    src.mkdir()
    for i in range(300):  # enough files that the copy takes measurable time
        (src / f"file_{i}.txt").write_text("x" * 200)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    async def emit(event_type: str, **payload) -> None:
        pass

    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    orch = _make_orchestrator(tmp_path)
    ticker_task = asyncio.create_task(ticker())
    start = time.monotonic()
    await orch._ingest_repository(str(src), workspace, emit)
    elapsed = time.monotonic() - start
    ticker_task.cancel()

    # If ingestion blocked the loop, the ticker would accumulate ~0 ticks
    # regardless of elapsed time. A healthy interleave ticks roughly once
    # per 10ms of wall-clock time the copy actually took.
    assert ticks > 0, "event loop was blocked solid during repository ingestion"
    if elapsed > 0.05:
        assert ticks >= elapsed / 0.01 * 0.3, (
            f"only {ticks} ticks during {elapsed:.3f}s - event loop starved, not truly concurrent"
        )
