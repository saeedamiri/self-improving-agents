"""Deterministic build gate: does the work even exist as valid code?

WP-07C. On run `20260830-083636-7739c2` the coder replaced a 76-line Python
module with two lines of prose. The file does not parse. The tester passed it,
the verifier reported "verified after 0 fix(es)", and the run parked at the
human gate presenting non-compiling code as completed work. Nothing in the
pipeline had ever tried to parse, import or compile anything - both evaluators
were models improvising an assessment.

That matters more than one bad output from a small model. The product's claim is
that evidence outranks confidence: an agent saying "done" only *requests* a
transition, and completion requires evaluator evidence. Here the evidence was
itself a model's opinion, and the cheapest, most objective failure signal there
is went undetected all the way to a person.

This is a **floor, not a quality bar**. The only question it answers is "is this
valid in its language". Linting, typing, formatting and the customer's own test
suite are all deliberately out of scope - the protected evaluator owns
acceptance, and every rule beyond "it parses" adds a way to reject a legitimate
change the customer never agreed to.

Like the rest of the control plane, this is plain deterministic code. No model
participates in the verdict.
"""

from __future__ import annotations

import ast
import json
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sia.core.orchestrator import IGNORED_WORKSPACE_DIRS, is_secret_filename


@dataclass(frozen=True)
class GateFinding:
    """One file that is not valid in its own language."""

    path: str
    checker: str
    message: str

    def as_bug(self) -> tuple[str, str]:
        return (f"{self.path} is not valid {self.checker}", self.message)


@dataclass(frozen=True)
class BuildGateResult:
    checked: list[str] = field(default_factory=list)
    findings: list[GateFinding] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    #: "changed" (only files differing from the baseline commit) or "workspace".
    scope: str = "workspace"

    @property
    def ok(self) -> bool:
        return not self.findings

    def summary(self) -> str:
        if self.ok:
            return f"build gate passed ({len(self.checked)} file(s) checked)"
        names = ", ".join(f.path for f in self.findings[:3])
        more = "" if len(self.findings) <= 3 else f" (+{len(self.findings) - 3} more)"
        return f"build gate FAILED: {len(self.findings)} file(s) do not parse - {names}{more}"


def _check_python(data: bytes) -> str | None:
    # Bytes, not text: the interpreter's own rules then apply - a UTF-8 BOM and
    # a PEP 263 coding declaration are both valid, and decoding first rejected
    # both. Found on 16 BOM-prefixed modules in this very repository.
    try:
        ast.parse(data)
    except SyntaxError as err:
        line = err.lineno if err.lineno is not None else "?"
        return f"SyntaxError at line {line}: {err.msg}"
    except ValueError as err:  # e.g. source containing null bytes
        return f"invalid source: {err}"
    return None


def _check_json(data: bytes) -> str | None:
    try:
        json.loads(data)
    except json.JSONDecodeError as err:
        return f"invalid JSON at line {err.lineno}: {err.msg}"
    except UnicodeDecodeError as err:
        return f"invalid encoding: {err}"
    return None


#: extension -> (language label, checker). Deliberately narrow: a floor that
#: works for the language actually being dogfooded beats a broad one that works
#: nowhere. Adding a language means adding a real parser, not a heuristic.
CHECKERS: dict[str, tuple[str, object]] = {
    ".py": ("Python", _check_python),
    ".json": ("JSON", _check_json),
}

#: Files that end in `.json` but are JSON-with-comments by their tool's own
#: definition. There is no JSONC parser here, so they are recorded as
#: unsupported - stripping comments with a regex would be exactly the heuristic
#: the rule above forbids.
_JSONC_PREFIXES = ("tsconfig", "jsconfig")
_JSONC_NAMES = {"devcontainer.json", ".devcontainer.json"}
_JSONC_DIRS = {".vscode", ".devcontainer"}


def _is_jsonc(rel_parts: tuple[str, ...]) -> bool:
    name = rel_parts[-1].lower()
    return (
        name.startswith(_JSONC_PREFIXES)
        or name in _JSONC_NAMES
        or any(part in _JSONC_DIRS for part in rel_parts[:-1])
    )


def _excluded(rel_parts: tuple[str, ...]) -> bool:
    return any(part in IGNORED_WORKSPACE_DIRS for part in rel_parts) or is_secret_filename(
        rel_parts[-1]
    )


def check_workspace(
    workspace: Path, *, paths: Iterable[str] | None = None
) -> BuildGateResult:
    """Parse every checkable file in the workspace (or just `paths`).

    Unsupported languages are *recorded*, never silently passed - "we did not
    check this" and "this is fine" must not look the same in the evidence.
    """
    workspace = Path(workspace)
    checked: list[str] = []
    findings: list[GateFinding] = []
    unsupported: list[str] = []

    if paths is not None:
        candidates = [workspace / p for p in paths]
    else:
        candidates = [p for p in workspace.rglob("*") if p.is_file()]

    for path in sorted(candidates):
        if not path.is_file():
            continue
        # Exclusions are matched against the path RELATIVE to the workspace.
        # Matching absolute parts silently filtered everything, because the
        # workspace itself lives under `runs/` - which is in the ignore set.
        # Caught by reading `files_checked: 0` in a real journal, not by review.
        rel_parts = path.relative_to(workspace).parts
        if _excluded(rel_parts):
            continue
        rel = "/".join(rel_parts)
        entry = CHECKERS.get(path.suffix.lower())
        if entry is None or (entry[0] == "JSON" and _is_jsonc(rel_parts)):
            unsupported.append(rel)
            continue
        label, checker = entry
        try:
            data = path.read_bytes()
        except OSError as err:
            findings.append(GateFinding(rel, label, f"unreadable: {err}"))
            continue
        problem = checker(data)  # type: ignore[operator]
        checked.append(rel)
        if problem:
            findings.append(GateFinding(rel, label, problem))

    return BuildGateResult(checked=checked, findings=findings, unsupported=unsupported)


def changed_paths(workspace: Path) -> list[str] | None:
    """Files added or modified since the workspace's baseline commit.

    None when the workspace is not its own git repository - the caller then
    falls back to a full scan. The `.git` check matters: a workspace under
    `runs/` of a checkout would otherwise have git walk up to *that* repository,
    where `runs/` is ignored, and report no changes - a silent pass.
    """
    workspace = Path(workspace)
    if not (workspace / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=workspace,
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    paths: list[str] = []
    entries = iter(proc.stdout.split(b"\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        status, path = entry[:2].decode("ascii", "replace"), entry[3:]
        if "R" in status or "C" in status:
            next(entries, None)  # -z puts the rename source in its own field
        if "D" in status:
            continue  # nothing left to parse
        paths.append(path.decode("utf-8", "replace"))
    return paths


def check_changes(workspace: Path) -> BuildGateResult:
    """Check only the agent's work: files changed since the baseline commit.

    A repository that already holds an invalid file - a deliberately broken test
    fixture, say - must not fail every round of every run and send the debugger
    after a file the agent never touched. Without a baseline, every file in the
    workspace is the agent's work, so the full scan is the right answer.
    """
    paths = changed_paths(workspace)
    if paths is None:
        return check_workspace(workspace)
    result = check_workspace(workspace, paths=paths)
    return BuildGateResult(
        checked=result.checked,
        findings=result.findings,
        unsupported=result.unsupported,
        scope="changed",
    )
