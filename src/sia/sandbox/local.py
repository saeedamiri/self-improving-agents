"""Local fallback sandbox: plain subprocesses confined to a host workspace dir.

No container isolation - intended for development only or when Docker Desktop
is unavailable. Command timeouts still apply.
"""

from __future__ import annotations

import asyncio
import time

from sia.sandbox.base import ExecResult, Sandbox, sandbox_env


class LocalSandbox(Sandbox):
    async def setup(self) -> None:
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

    async def exec(self, cmd: str, *, timeout_seconds: int | None = None) -> ExecResult:
        timeout = timeout_seconds or 60
        started = time.monotonic()
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=self.workspace_dir,
            # WP-07D: never inherit the host environment. Without this the
            # agent's shell sees every provider key, SIA_ACCESS_TOKEN and the
            # database DSN - and `printenv` walks straight past WP-07B's
            # filesystem exclusions. Deny by default; see sandbox_env().
            env=sandbox_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            timed_out = False
        except TimeoutError:
            proc.kill()
            await proc.wait()
            out, err = b"", b"timeout exceeded"
            timed_out = True
        duration_ms = int((time.monotonic() - started) * 1000)
        return ExecResult(
            cmd=cmd,
            stdout=out.decode("utf-8", errors="replace"),
            stderr=err.decode("utf-8", errors="replace"),
            # A terminated process reports an arbitrary OS code; normalize to 124.
            exit_code=124 if timed_out else (proc.returncode if proc.returncode is not None else 1),
            duration_ms=duration_ms,
            timed_out=timed_out,
        )

    async def teardown(self) -> None:
        pass
