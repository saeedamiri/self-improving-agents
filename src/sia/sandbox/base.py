"""Sandbox abstraction: agents execute commands inside an isolated workspace.

Two implementations:
- DockerSandbox: commands run in a Docker container with the task workspace mounted
- LocalSandbox: fallback running subprocesses directly in a host directory

Both expose the same interface so the rest of the system never cares which is active.
"""

from __future__ import annotations

import os
import shutil
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from sia.config import Settings

#: Environment variables a sandboxed command is allowed to inherit from the host.
#:
#: WP-07D. `LocalSandbox.exec` previously passed no `env=`, so the agent's shell
#: inherited every variable the server process held - provider keys,
#: `SIA_ACCESS_TOKEN`, `SIA_DATABASE_URL` with its password. `WP-07B` had just
#: stopped the `.env` *file* reaching the workspace; this was the same secrets
#: arriving by `printenv` instead of `read_file`.
#:
#: Deny by default, the way `EgressGuard` already treats the network: nothing is
#: inherited unless it is named here. The list is deliberately the minimum a
#: build needs, because an over-tight environment fails with errors that look
#: nothing like "your environment is too small".
#:
#: Companion policies, kept findable from each other: `IGNORED_WORKSPACE_DIRS`
#: and `EXCLUDED_SECRET_FILES` in `sia/core/orchestrator.py` govern what reaches
#: the workspace on disk; this governs what reaches the process.
_COMMON_ALLOWED = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TZ",
)
_POSIX_ALLOWED = (
    "HOME",
    "SHELL",
    "TERM",
    "TMPDIR",
    "USER",
    "LOGNAME",
)
_WINDOWS_ALLOWED = (
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "PROGRAMDATA",
    "SYSTEMDRIVE",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
)

ALLOWED_SANDBOX_ENV: frozenset[str] = frozenset(
    _COMMON_ALLOWED + (_WINDOWS_ALLOWED if sys.platform == "win32" else _POSIX_ALLOWED)
)


def sandbox_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a sandboxed command's environment from scratch.

    Only `ALLOWED_SANDBOX_ENV` names are carried over from the host. `extra` is
    for values the orchestrator deliberately injects; it is never a route for
    host secrets, which belong behind the secret broker's scoped leases.

    Windows lookups are case-insensitive in `os.environ`, but the keys are
    returned with their canonical casing so a child process sees what it
    expects.
    """
    env: dict[str, str] = {}
    for name in ALLOWED_SANDBOX_ENV:
        value = os.environ.get(name)
        if value is not None:
            env[name] = value
    if extra:
        env.update(extra)
    return env


class SandboxUnavailable(RuntimeError):
    pass


@dataclass
class ExecResult:
    cmd: str
    stdout: str
    stderr: str
    exit_code: int
    duration_ms: int
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


class Sandbox(ABC):
    """A workspace-bound execution environment."""

    def __init__(self, workspace_dir: Path) -> None:
        self.workspace_dir = Path(workspace_dir)

    @abstractmethod
    async def setup(self) -> None:
        """Prepare the environment (start container / ensure dirs)."""

    @abstractmethod
    async def exec(self, cmd: str, *, timeout_seconds: int | None = None) -> ExecResult:
        """Run a shell command inside the environment."""

    @abstractmethod
    async def teardown(self) -> None:
        """Clean up (stop container / nothing for local)."""

    # -- file helpers shared by both implementations -------------------------

    def write_file(self, rel_path: str, content: str) -> Path:
        target = self.resolve(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def read_file(self, rel_path: str) -> str:
        return self.resolve(rel_path).read_text(encoding="utf-8")

    def resolve(self, rel_path: str) -> Path:
        candidate = (self.workspace_dir / rel_path).resolve()
        if not candidate.is_relative_to(self.workspace_dir.resolve()):
            raise ValueError(f"path escapes workspace: {rel_path}")
        return candidate


def make_workspace(run_root: Path, run_id: str) -> Path:
    workspace = Path(run_root) / run_id / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


async def create_sandbox(settings: Settings, run_id: str) -> tuple[Sandbox, Path]:
    """Create the configured sandbox; fall back to local mode if Docker is unavailable."""
    from sia.sandbox.docker_sandbox import DockerSandbox
    from sia.sandbox.local import LocalSandbox

    workspace = make_workspace(Path(settings.run_root), run_id)
    if settings.sandbox.mode == "docker":
        if not shutil.which("docker"):
            print("[sandbox] docker CLI not found, falling back to local mode")
            box = LocalSandbox(workspace)
        else:
            box = DockerSandbox(settings, run_id)
            try:
                await box.setup()
                return box, workspace
            except SandboxUnavailable as err:
                print(f"[sandbox] Docker unavailable ({err}), falling back to local mode")
        box = LocalSandbox(workspace)
    else:
        box = LocalSandbox(workspace)
    await box.setup()
    return box, workspace
