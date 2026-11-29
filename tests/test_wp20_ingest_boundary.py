"""WP-20 — only permitted directories may be ingested as a repository.

`_ingest_repository` validated only that the path `is_dir()`. With the workspace
read-back endpoints, that composed into arbitrary file read for anyone holding
the access token:

    POST /api/runs {"repo_path": "C:/Users/alice"}   -> server copies it
    GET  /api/runs/<id>/files                        -> lists what it copied
    GET  /api/runs/<id>/file?path=...                -> returns the contents

The traversal guard on `/file` is correct and was never the relevant control:
ingestion brings the files *inside* the workspace first. The agent never had to
cooperate - this is the HTTP API alone.

Deny by default, refuse before touching the filesystem, and say why.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sia.config import load_settings
from sia.core.orchestrator import Orchestrator, ingest_rejection


def _permitting(root: Path):
    """Minimal settings stand-in permitting ingestion from `root`."""

    from types import SimpleNamespace

    return SimpleNamespace(ingest=SimpleNamespace(allowed_roots=[root]))


def _tree(root: Path) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    return root


# -- the boundary itself ---------------------------------------------------------------


def test_empty_allowlist_refuses_everything(tmp_path: Path) -> None:
    """Deny by default: an unconfigured install ingests nothing at all."""
    reason = ingest_rejection(_tree(tmp_path / "repo"), [])
    assert reason and "not configured" in reason


def test_path_inside_an_allowed_root_is_permitted(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    repo = _tree(root / "thing")
    assert ingest_rejection(repo, [root]) is None
    assert ingest_rejection(root, [root]) is None, "the root itself is permitted"


def test_path_outside_every_allowed_root_is_refused(tmp_path: Path) -> None:
    allowed = tmp_path / "projects"
    allowed.mkdir()
    outside = _tree(tmp_path / "secrets")
    reason = ingest_rejection(outside, [allowed])
    assert reason and "outside the permitted roots" in reason
    assert str(allowed) in reason, "the message must say what IS allowed"


def test_sibling_prefix_is_not_treated_as_inside(tmp_path: Path) -> None:
    """`/projects-private` must not pass because it starts with `/projects`."""
    allowed = tmp_path / "projects"
    allowed.mkdir()
    sneaky = _tree(tmp_path / "projects-private")
    assert ingest_rejection(sneaky, [allowed]) is not None


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges")
def test_symlink_cannot_escape_an_allowed_root(tmp_path: Path) -> None:
    """A link planted inside an allowed root must not reach outside it."""
    allowed = tmp_path / "projects"
    allowed.mkdir()
    secret = _tree(tmp_path / "elsewhere")
    link = allowed / "innocent"
    link.symlink_to(secret, target_is_directory=True)
    assert ingest_rejection(link, [allowed]) is not None


def test_nonexistent_configured_root_matches_nothing(tmp_path: Path) -> None:
    """A stale entry in the config must not crash, nor silently allow."""
    repo = _tree(tmp_path / "repo")
    reason = ingest_rejection(repo, [tmp_path / "does-not-exist"])
    assert reason is not None


def test_missing_path_is_reported_not_raised(tmp_path: Path) -> None:
    reason = ingest_rejection(tmp_path / "nope", [tmp_path])
    assert reason and "could not be resolved" in reason


# -- shipped configuration -------------------------------------------------------------


def test_shipped_config_refuses_the_home_directory() -> None:
    settings = load_settings(Path("config/settings.yaml"), env_file=None)
    roots = settings.ingest.allowed_roots
    assert roots, "an empty shipped allowlist would make repo work impossible"
    assert ingest_rejection(Path.home(), roots) is not None, (
        "a fresh install must not be able to ingest the user's home directory"
    )
    assert ingest_rejection(Path.cwd(), roots) is None, (
        "the repository itself must remain ingestable for dogfooding"
    )


def test_relative_roots_do_not_depend_on_the_process_cwd(monkeypatch, tmp_path) -> None:
    """A root of ".." must not mean "parent of wherever we were launched".

    Otherwise starting the server from a drive root would quietly permit the
    entire drive - an unacceptable failure mode for this particular control.
    """
    cfg = Path("config/settings.yaml").resolve()
    monkeypatch.chdir(tmp_path)
    roots = load_settings(cfg, env_file=None).ingest.allowed_roots
    assert all(Path(r).is_absolute() for r in roots)
    assert ingest_rejection(Path.home(), roots) is not None


# -- end to end: nothing is copied on refusal ------------------------------------------


@pytest.mark.asyncio
async def test_refused_ingestion_copies_nothing_and_leaves_evidence(
    tmp_path: Path,
) -> None:
    """The acceptance criterion: verified by listing the workspace."""
    allowed = tmp_path / "projects"
    allowed.mkdir()
    outside = _tree(tmp_path / "private")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    events: list[tuple[str, dict]] = []

    async def emit(event_type: str, **payload):
        events.append((event_type, payload))

    orch = Orchestrator.__new__(Orchestrator)
    orch._settings = _permitting(allowed)

    with pytest.raises(RuntimeError, match="outside the permitted roots"):
        await orch._ingest_repository(str(outside), workspace, emit)

    assert not list(workspace.rglob("*")), "a refused ingest must copy nothing"
    assert [t for t, _ in events] == ["repo.rejected"]
    assert "outside the permitted roots" in events[0][1]["reason"]


@pytest.mark.asyncio
async def test_permitted_ingestion_still_works(tmp_path: Path) -> None:
    """A boundary that breaks legitimate use is a worse bug than the hole."""
    allowed = tmp_path / "projects"
    allowed.mkdir()
    repo = _tree(allowed / "thing")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    events: list[str] = []

    async def emit(event_type: str, **payload):
        events.append(event_type)

    orch = Orchestrator.__new__(Orchestrator)
    orch._settings = _permitting(allowed)
    await orch._ingest_repository(str(repo), workspace, emit)

    assert (workspace / "src" / "app.py").is_file()
    assert "repo.loaded" in events
    assert "repo.rejected" not in events
