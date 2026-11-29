"""Deterministic Git integration services for Stage 4 integration nodes.

PHASE_2_PLAN.md §9: "Add an integrator role backed by deterministic Git
services, merge ordering, conflict records, and whole-product checks."

This module is that deterministic backing. It is plain synchronous code on
purpose: merging is a control-plane operation whose steps must be inspectable
and reproducible, not an LLM decision. Integration nodes (WorkflowSpec type
"integration") use it when the workspace is a git repository with parallel
branch work; the pure helpers are usable without a git binary.

All functions here are deterministic: given the same repo state and inputs,
the same commands run in the same order producing the same records.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ConflictRecord:
    """One unresolved path from a failed merge - evidence, never auto-resolved."""

    source_ref: str
    path: str


@dataclass(frozen=True)
class MergeOutcome:
    source_ref: str
    ok: bool
    conflicts: tuple[ConflictRecord, ...] = ()

    @property
    def conflict_paths(self) -> list[str]:
        return [c.path for c in self.conflicts]


@dataclass(frozen=True)
class CheckReport:
    """Result of one whole-product check command after a merge."""

    command: str
    exit_code: int | None
    output_tail: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.exit_code == 0


def plan_merge_order(branches: Iterable[str]) -> list[str]:
    """Deterministic merge order for parallel branch work.

    Sorted lexicographically and de-duplicated so that the same set of lanes
    always merges identically regardless of discovery order. Conflict-free
    fast-forwardable branches would allow reordering heuristics later; Stage 4
    fixes the order instead so failures are reproducible.
    """
    seen: dict[str, None] = {}
    for ref in branches:
        if ref:
            seen.setdefault(ref, None)
    return sorted(seen)


class GitIntegrationService:
    """Thin, auditable wrapper around the git CLI for one workspace."""

    def __init__(self, repo_path: Path | str, git_bin: str = "git") -> None:
        self.repo = Path(repo_path)
        self.git_bin = git_bin

    # -- plumbing -------------------------------------------------------------

    def _run(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.git_bin, *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    # -- integration primitives ---------------------------------------------------

    def current_branch(self) -> str:
        out = self._run("rev-parse", "--abbrev-ref", "HEAD")
        return out.stdout.strip()

    def commit_all(self, message: str) -> str | None:
        """Stage everything and commit; returns the new commit hash.

        Idempotent: when there is nothing to consolidate (clean worktree),
        no empty commit is created and None is returned - repeated
        integration passes over unchanged territory are free.
        """
        add = self._run("add", "-A")
        if add.returncode != 0:
            raise RuntimeError(f"git add failed: {add.stderr.strip()}")
        pending = self._run("status", "--porcelain")
        if not pending.stdout.strip():
            return None
        commit = self._run("commit", "-m", message, "--allow-empty")
        if commit.returncode != 0:
            raise RuntimeError(f"git commit failed: {commit.stderr.strip()}")
        rev = self._run("rev-parse", "HEAD")
        return rev.stdout.strip() or None

    def merge(self, source_ref: str) -> MergeOutcome:
        """Merge source_ref with --no-ff; conflicts become ConflictRecords."""
        result = self._run("merge", "--no-ff", "--no-edit", source_ref)
        if result.returncode == 0:
            return MergeOutcome(source_ref=source_ref, ok=True)
        listing = self._run(
            "diff", "--name-only", "--diff-filter=U", timeout=30.0
        )
        conflicted = sorted(
            ln.strip() for ln in listing.stdout.splitlines() if ln.strip()
        )
        if not conflicted:
            # The merge failed for a non-conflict reason; leave the tree as-is
            # and surface the raw failure as a single synthetic record.
            raise RuntimeError(
                f"git merge {source_ref} failed without conflicts: "
                f"{result.stderr.strip()[:500]}"
            )
        return MergeOutcome(
            source_ref=source_ref,
            ok=False,
            conflicts=tuple(
                ConflictRecord(source_ref=source_ref, path=p) for p in conflicted
            ),
        )

    def abort_merge(self) -> None:
        self._run("merge", "--abort")

    def checkout(self, ref: str) -> None:
        out = self._run("checkout", "-q", ref)
        if out.returncode != 0:
            raise RuntimeError(f"git checkout {ref} failed: {out.stderr.strip()}")

    def integrate_branches(
        self,
        branches: Iterable[str],
        *,
        into: str | None = None,
        on_conflict: str = "abort",
    ) -> list[MergeOutcome]:
        """Merge a full lane set in deterministic order.

        into: the integration target ref. Defaults to whatever HEAD currently
        points at; passing an explicit trunk ref makes the operation repeatable
        regardless of ambient checkout state.
        on_conflict="abort": first conflict stops further merges and the
        conflicting merge is rolled back, leaving the conflict recorded in the
        returned outcome (evidence for the integrator/human), not the worktree.
        """
        if into is not None:
            self.checkout(into)
        outcomes: list[MergeOutcome] = []
        for ref in plan_merge_order(branches):
            outcome = self.merge(ref)
            outcomes.append(outcome)
            if not outcome.ok:
                if on_conflict == "abort":
                    self.abort_merge()
                    break
                raise RuntimeError(f"unhandled conflict policy: {on_conflict}")
        return outcomes

    def whole_product_check(self, command: list[str], timeout: float = 600.0) -> CheckReport:
        """Run one post-merge verification command over the integrated product."""
        try:
            proc = subprocess.run(
                command,
                cwd=self.repo,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            tail = (proc.stdout + "\n" + proc.stderr)[-2000:]
            return CheckReport(command=" ".join(command), exit_code=proc.returncode,
                               output_tail=tail)
        except TimeoutError:
            return CheckReport(command=" ".join(command), exit_code=None,
                               output_tail="", timed_out=True)
