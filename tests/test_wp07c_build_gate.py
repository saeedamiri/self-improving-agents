"""WP-07C — code that does not parse cannot reach the human gate.

On run `20260830-083636-7739c2` the coder replaced a 76-line Python module with
two lines of prose. The tester passed it, the verifier reported "verified after
0 fix(es)", and the run parked at `approval.requested` presenting non-compiling
code as completed work. Nothing had tried to parse anything.

The gate is a floor, not a quality bar: the only question is "is this valid in
its language". These tests pin both halves of that - it catches the real defect,
and it does not reject legitimate work.
"""

from __future__ import annotations

from pathlib import Path

from sia.core.build_gate import check_workspace


def _ws(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "ws"
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def test_catches_the_actual_defect_that_shipped(tmp_path: Path) -> None:
    """The exact shape of what reached the human gate on 2026-08-30."""
    ws = _ws(
        tmp_path,
        {
            "server/auth.py": (
                "# Module-level docstring for server/auth.py\n\n"
                "This module contains the shared-token middleware, which is "
                "responsible for validating and managing shared tokens.\n"
            )
        },
    )
    result = check_workspace(ws)
    assert not result.ok
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.path == "server/auth.py"
    assert finding.checker == "Python"
    assert "SyntaxError" in finding.message
    assert "does not parse" in result.summary() or "FAILED" in result.summary()


def test_valid_code_passes_untouched(tmp_path: Path) -> None:
    ws = _ws(
        tmp_path,
        {
            "src/app.py": '"""A docstring."""\n\n\ndef greet(name):\n    return name\n',
            "data/config.json": '{"ok": true}',
            "README.md": "# not a checkable language\n",
        },
    )
    result = check_workspace(ws)
    assert result.ok, [f.message for f in result.findings]
    assert "src/app.py" in result.checked
    assert "data/config.json" in result.checked
    assert "README.md" in result.unsupported


def test_unsupported_is_recorded_not_silently_passed(tmp_path: Path) -> None:
    """"We did not check this" and "this is fine" must not look the same."""
    ws = _ws(tmp_path, {"main.rs": "fn main() { this is not rust ]]]"})
    result = check_workspace(ws)
    assert result.ok, "an unchecked language must not be reported as a failure"
    assert "main.rs" in result.unsupported
    assert "main.rs" not in result.checked


def test_invalid_json_is_caught(tmp_path: Path) -> None:
    ws = _ws(tmp_path, {"package.json": '{"name": "x",,}'})
    result = check_workspace(ws)
    assert not result.ok
    assert result.findings[0].checker == "JSON"


def test_ignores_vendored_dirs_and_credentials(tmp_path: Path) -> None:
    """The gate must not fail a run over a broken file in .venv or a secret."""
    ws = _ws(
        tmp_path,
        {
            "src/app.py": "x = 1\n",
            ".venv/Lib/broken.py": "def (((:\n",
            "node_modules/pkg/bad.py": "!!!\n",
            ".env": "KEY=value\n",
        },
    )
    result = check_workspace(ws)
    assert result.ok, [f.path for f in result.findings]
    assert result.checked == ["src/app.py"]
    assert ".env" not in result.unsupported


def test_can_scope_to_changed_paths(tmp_path: Path) -> None:
    ws = _ws(tmp_path, {"a.py": "x = 1\n", "b.py": "def (((:\n"})
    assert check_workspace(ws, paths=["a.py"]).ok
    assert not check_workspace(ws, paths=["b.py"]).ok


def test_findings_render_as_bugs_for_the_debugger(tmp_path: Path) -> None:
    """A gate failure has to route through the normal bounded fix path."""
    ws = _ws(tmp_path, {"broken.py": "def (((:\n"})
    finding = check_workspace(ws).findings[0]
    title, details = finding.as_bug()
    assert "broken.py" in title
    assert "Python" in title
    assert details, "the debugger needs the actual parser message"


def test_empty_and_unreadable_files_do_not_crash_the_gate(tmp_path: Path) -> None:
    ws = _ws(tmp_path, {"empty.py": "", "fine.py": "pass\n"})
    (ws / "binary.py").write_bytes(b"\xff\xfe\x00\x01not utf-8")
    result = check_workspace(ws)
    assert "empty.py" in result.checked, "an empty file is valid Python"
    assert any(f.path == "binary.py" for f in result.findings)


def test_exclusions_are_relative_to_the_workspace(tmp_path: Path) -> None:
    """A workspace living under an ignored directory name must still be checked.

    Production workspaces are `runs/<run_id>/workspace`, and `runs` is in
    IGNORED_WORKSPACE_DIRS. Matching against absolute path parts filtered every
    file and the gate reported `files_checked: 0` while passing everything -
    found by reading a real journal, so it is pinned here.
    """
    root = tmp_path / "runs" / "20260830-000000-abcdef" / "workspace"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "broken.py").write_text("def (((:\n", encoding="utf-8")

    result = check_workspace(root)
    assert result.checked, "files under a runs/ ancestor must still be checked"
    assert not result.ok, "the gate must still catch the syntax error"


# --- 2026-09-23: false positives found by running the gate on a real workspace
#
# Replaying `check_workspace` over run `20260830-083636-7739c2`'s workspace
# caught `server/auth.py` - and 18 perfectly valid files beside it: 16 Python
# modules that begin with a UTF-8 BOM (which the interpreter accepts) and two
# commented `tsconfig.*.json` files (which TypeScript accepts). Because the gate
# scanned the whole workspace every round, every dogfood run on this repository
# would have failed every round, and the debugger would have been sent to "fix"
# files the agent never touched.


def _git(ws: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=ws,
        check=True,
        capture_output=True,
    )


def test_python_with_utf8_bom_is_valid(tmp_path: Path) -> None:
    ws = _ws(tmp_path, {})
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "bom.py").write_bytes(b"\xef\xbb\xbfx = 1\n")
    result = check_workspace(ws)
    assert result.ok, [f.message for f in result.findings]
    assert "bom.py" in result.checked


def test_python_encoding_declaration_is_honoured(tmp_path: Path) -> None:
    """PEP 263: the file says what it is, and the interpreter believes it."""
    ws = _ws(tmp_path, {})
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "latin.py").write_bytes(b"# -*- coding: latin-1 -*-\nname = '\xe9'\n")
    assert check_workspace(ws).ok


def test_commented_tsconfig_is_not_a_failure(tmp_path: Path) -> None:
    """tsconfig is JSON-with-comments. No real parser here, so it is recorded
    as unchecked rather than guessed at."""
    ws = _ws(
        tmp_path,
        {
            "web/tsconfig.app.json": '{\n  /* Bundler mode */\n  "strict": true\n}\n',
            ".vscode/settings.json": '{\n  // editor\n  "a": 1\n}\n',
        },
    )
    result = check_workspace(ws)
    assert result.ok, [f.message for f in result.findings]
    assert "web/tsconfig.app.json" in result.unsupported
    assert ".vscode/settings.json" in result.unsupported


def test_pre_existing_invalid_files_do_not_fail_the_agent(tmp_path: Path) -> None:
    """Only the agent's changes are its work. A repository that already holds
    an invalid file - a deliberately broken test fixture, say - must not fail
    every round of every run."""
    from sia.core.build_gate import check_changes

    ws = _ws(
        tmp_path,
        {"fixtures/broken.json": "{not json", "src/app.py": "x = 1\n"},
    )
    _git(ws, "init")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-m", "baseline")

    (ws / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    (ws / "src" / "new.py").write_text("y = 3\n", encoding="utf-8")
    result = check_changes(ws)
    assert result.ok, [f.path for f in result.findings]
    assert sorted(result.checked) == ["src/app.py", "src/new.py"]

    # ...but a change that breaks syntax, modified or brand new, is still caught.
    (ws / "src" / "new.py").write_text("def (((:\n", encoding="utf-8")
    result = check_changes(ws)
    assert [f.path for f in result.findings] == ["src/new.py"]
