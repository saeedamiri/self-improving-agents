"""WP-07A — the coder's repository map must show source files, not git plumbing.

Pinned in the style of `tests/test_verifier_audit_2026_08_26.py`: the defect is
written as a failing test first, marked `xfail(strict=True)`, then the marker is
removed once the fix lands.

The defect, as found on 2026-08-27 by inspecting a logged `llm.call` event during
a WP-08 dogfood run and re-diagnosed on 2026-08-29:

`Orchestrator._execute_subtasks` built `files_before` with an unpruned
`workspace.rglob("*")` and no exclusion list. By that point the workspace
contains a `.git/` directory, because `_ingest_repository` creates one for the
immutable baseline commit. `sorted()` orders `.git/...` ahead of every real
source path, and `compile_context` takes only `repo_files[:200]` — so every slot
was consumed by git internals and the model saw no project file at all.

That is not "noisy context". It is a repository map with zero signal, handed to
an agent asked to modify an existing repository.
"""

from __future__ import annotations

from pathlib import Path

from sia.core.context import compile_context
from sia.core.orchestrator import IGNORED_WORKSPACE_DIRS, list_workspace_files


def _make_workspace(root: Path, *, git_objects: int = 400) -> Path:
    """A workspace shaped like a real one: source files plus a baseline .git."""
    (root / "src" / "sia" / "core").mkdir(parents=True)
    (root / "src" / "sia" / "core" / "orchestrator.py").write_text("# real source\n")
    (root / "src" / "sia" / "core" / "context.py").write_text("# real source\n")
    (root / "server").mkdir()
    (root / "server" / "main.py").write_text("# real source\n")
    (root / "README.md").write_text("# real project\n")

    # The baseline commit's object store - hundreds of files that sort first.
    objects = root / ".git" / "objects"
    objects.mkdir(parents=True)
    for i in range(git_objects):
        shard = objects / f"{i % 256:02x}"
        shard.mkdir(exist_ok=True)
        (shard / f"{i:038x}").write_bytes(b"\x00binary")
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    # Other junk a real workspace accumulates.
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "orchestrator.cpython-312.pyc").write_bytes(b"\x00")
    (root / ".venv" / "Lib").mkdir(parents=True)
    (root / ".venv" / "Lib" / "site.py").write_text("# vendored\n")
    return root


def test_workspace_listing_excludes_git_and_vendored_dirs(tmp_path: Path) -> None:
    """The listing itself must never surface excluded directories."""
    ws = _make_workspace(tmp_path / "ws")
    files = list_workspace_files(ws)

    assert files, "listing must not be empty"
    assert not [f for f in files if f.startswith(".git/")], "git internals leaked"
    assert not [f for f in files if "__pycache__" in f], "pycache leaked"
    assert not [f for f in files if f.startswith(".venv/")], "virtualenv leaked"

    assert "src/sia/core/orchestrator.py" in files
    assert "server/main.py" in files
    assert "README.md" in files


def test_compiled_context_repository_map_contains_real_source(tmp_path: Path) -> None:
    """The regression that actually matters: what the model ends up seeing.

    This is the end-to-end shape of the bug - listing feeds `compile_context`,
    which slices to 200 entries and clips to a character budget. A listing that
    is merely "sorted with .git first" passes a naive listing check and still
    produces a useless map here.
    """
    ws = _make_workspace(tmp_path / "ws")
    compiled = compile_context(
        goal="Add a health endpoint",
        work_order_title="Modify the server",
        repo_files=list_workspace_files(ws),
    )

    assert "REPOSITORY MAP" in compiled.text
    assert ".git/objects" not in compiled.text, "git plumbing reached the model"
    for expected in ("src/sia/core/orchestrator.py", "server/main.py"):
        assert expected in compiled.text, f"{expected} missing from the model's map"


def test_listing_prunes_rather_than_filters(tmp_path: Path) -> None:
    """Excluded directories must never be walked into, not merely filtered out.

    This is the performance half of the same bug, and the reason
    `_ingest_repository` was rewritten on 2026-08-27: `Path.rglob` fully
    enumerates `.venv`/`.git`/`node_modules` before any ignore check can run.
    Asserted structurally - a sentinel directory that would raise if descended.
    """
    ws = _make_workspace(tmp_path / "ws", git_objects=5)
    walked: list[str] = []
    real_walk = __import__("os").walk

    def spy(top, *a, **kw):
        for dirpath, dirnames, filenames in real_walk(top, *a, **kw):
            walked.append(str(dirpath))
            yield dirpath, dirnames, filenames

    import sia.core.orchestrator as orch

    original = orch.os.walk
    orch.os.walk = spy
    try:
        list_workspace_files(ws)
    finally:
        orch.os.walk = original

    assert walked, "listing must use a prunable walk"
    assert not [d for d in walked if ".git" in Path(d).parts], (
        "descended into .git - the walk is not pruning"
    )


def test_exclusion_set_is_shared_with_ingestion() -> None:
    """One constant, used by both call sites - not two literals that drift."""
    for name in (".git", "__pycache__", "node_modules", ".venv", "runs", "media"):
        assert name in IGNORED_WORKSPACE_DIRS


# -- the other half of the same defect ------------------------------------------------
#
# Excluding .git/ is necessary but not sufficient. A plain alphabetical slice
# still spends the whole character budget on whatever sorts first: measured on
# this repository (432 files), the map covered `.claude` through `config` and
# `src/`, `server/`, `tests/` and `docs/` never appeared at all.


def test_repository_map_represents_every_top_level_directory() -> None:
    """Breadth beats depth: a coder must be able to see that a directory exists."""
    paths = (
        [f"src/sia/core/module_{i:03}.py" for i in range(300)]
        + [f"config/teams/team_{i:03}.yaml" for i in range(120)]
        + ["server/main.py", "server/auth.py"]
        + [f"tests/test_{i:03}.py" for i in range(60)]
        + ["README.md"]
    )
    compiled = compile_context(
        goal="Add a health endpoint",
        work_order_title="Modify the server",
        repo_files=sorted(paths),
    )
    text = compiled.text
    for directory in ("src/", "config/", "server/", "tests/"):
        assert f"\n{directory}" in "\n" + text, f"{directory} absent from the map"
    assert "server/main.py" in text, "a two-file directory must not be crowded out"


def test_repository_map_states_what_it_elided() -> None:
    """Silent truncation is what made the original bug invisible for two sessions."""
    paths = sorted(f"src/pkg/mod_{i:04}.py" for i in range(500))
    compiled = compile_context(goal="g", work_order_title="t", repo_files=paths)
    assert "more file(s) not listed" in compiled.text
    assert "shown/total per directory" in compiled.text


def test_repository_map_is_deterministic_and_within_budget() -> None:
    paths = sorted(
        [f"a/{i}.py" for i in range(200)] + [f"b/{i}.py" for i in range(200)]
    )
    first = compile_context(goal="g", work_order_title="t", repo_files=paths).text
    second = compile_context(goal="g", work_order_title="t", repo_files=paths).text
    assert first == second

    body = first.split("REPOSITORY MAP (files)")[1].split("\n## ")[0]
    listed = [ln for ln in body.splitlines() if ln.strip() and not ln.startswith("...")]
    assert sum(len(ln) + 1 for ln in listed) <= 2500
