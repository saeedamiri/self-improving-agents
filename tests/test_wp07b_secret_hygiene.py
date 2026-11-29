"""WP-07B — credential files must never be copied into a run workspace.

Found 2026-08-30 while verifying WP-07A, by listing what an ingested workspace
actually contained rather than by reading code: `_ingest_repository` excluded
directories but not files, so `.env` - holding a live `OPENCODE_API_KEY`, and
gitignored precisely because it holds credentials - was copied verbatim into
every run workspace, where the coder role holds `read_file` and `list_files`.

`.gitignore` gives no protection here: ingestion copies from the working
directory, not from git.

This is the opposite of the principle the rest of the security stack is built
on - the secret broker exists so values are never returned by any API, and the
redactor exists so secrets mask before persistence. Copying a plaintext
credential file into a model-readable workspace routes around both.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sia.core.orchestrator import (
    EXCLUDED_SECRET_FILES,
    Orchestrator,
    is_secret_filename,
)


def test_secret_filename_matcher_covers_the_realistic_cases() -> None:
    for name in (
        ".env",
        ".env.local",
        ".env.production",
        "id_rsa",
        "server.pem",
        "private.key",
        ".netrc",
        ".npmrc",
        "credentials.json",
        "cert.p12",
        "bundle.pfx",
    ):
        assert is_secret_filename(name), f"{name} should be withheld"


def test_example_and_ordinary_files_are_not_withheld() -> None:
    """Losing .env.example breaks legitimate setup tasks - it holds no secrets."""
    for name in (
        ".env.example",
        ".env.sample",
        ".env.template",
        "main.py",
        "keyboard.py",
        "README.md",
        "settings.yaml",
        "monkey.json",
    ):
        assert not is_secret_filename(name), f"{name} should be copied normally"


def _permitting(root: Path):
    """Minimal settings stand-in permitting ingestion from `root` (WP-20)."""

    from types import SimpleNamespace

    return SimpleNamespace(ingest=SimpleNamespace(allowed_roots=[root]))


def _source_repo(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n")
    (root / "README.md").write_text("# project\n")
    (root / ".env").write_text("OPENCODE_API_KEY=sk-a-real-looking-secret-value\n")
    (root / ".env.example").write_text("OPENCODE_API_KEY=\n")
    (root / "deploy.pem").write_text("-----BEGIN PRIVATE KEY-----\n")
    return root


@pytest.mark.asyncio
async def test_ingestion_withholds_credentials_but_keeps_the_example(
    tmp_path: Path,
) -> None:
    """The acceptance criterion: list the workspace, do not read the code."""
    src = _source_repo(tmp_path / "source")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    events: list[tuple[str, dict]] = []

    async def emit(event_type: str, **payload):
        events.append((event_type, payload))

    orch = Orchestrator.__new__(Orchestrator)  # no DB/sandbox needed for ingestion
    orch._settings = _permitting(tmp_path)  # WP-20: declare what may be ingested
    await orch._ingest_repository(str(src), workspace, emit)

    present = {p.name for p in workspace.rglob("*") if p.is_file()}
    assert ".env" not in present, "a live credential file reached the workspace"
    assert "deploy.pem" not in present, "a private key reached the workspace"

    assert ".env.example" in present, "setup template must survive"
    assert "app.py" in present and "README.md" in present

    # Silent exclusion is its own failure mode: a build that fails for want of a
    # config file has to be diagnosable.
    withheld = [p for t, p in events if t == "repo.secrets_withheld"]
    assert withheld, "ingestion must report what it withheld"
    assert withheld[0]["count"] == 2
    # ...but never the contents, and never the full paths.
    assert "sk-a-real-looking-secret-value" not in str(withheld[0])


@pytest.mark.asyncio
async def test_no_event_when_there_is_nothing_to_withhold(tmp_path: Path) -> None:
    src = tmp_path / "clean"
    src.mkdir()
    (src / "app.py").write_text("x = 1\n")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    events: list[str] = []

    async def emit(event_type: str, **payload):
        events.append(event_type)

    orch = Orchestrator.__new__(Orchestrator)
    orch._settings = _permitting(tmp_path)
    await orch._ingest_repository(str(src), workspace, emit)
    assert "repo.secrets_withheld" not in events


def test_policy_is_one_visible_object() -> None:
    """Directory and file exclusions live together, not in two drifting places."""
    assert ".env" in EXCLUDED_SECRET_FILES
    assert isinstance(EXCLUDED_SECRET_FILES, frozenset)


def test_workspace_listing_also_hides_credentials(tmp_path: Path) -> None:
    """Defence in depth: even if a secret is present, do not advertise it.

    A workspace can contain a credential file that ingestion never placed there
    - written by a build step, or left by an earlier run - so the listing that
    becomes the model's repository map filters them too.
    """
    from sia.core.orchestrator import list_workspace_files

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("x = 1\n")
    (ws / ".env").write_text("SECRET=1\n")

    files = list_workspace_files(ws)
    assert "src/app.py" in files
    assert ".env" not in files

