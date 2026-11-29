"""Docker-backed sandbox: persistent container per run, workspace bind-mounted at /workspace.

Commands execute via `docker exec` inside that container. All docker SDK calls are
sync, so they are wrapped in asyncio.to_thread to keep the event loop responsive.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sia.config import Settings
from sia.sandbox.base import ExecResult, Sandbox, SandboxUnavailable

_WORKSPACE_MOUNT = "/workspace"
_pool = ThreadPoolExecutor(max_workers=4)


class DockerSandbox(Sandbox):
    def __init__(self, settings: Settings, run_id: str) -> None:
        super().__init__(workspace_dir=Path(settings.run_root) / run_id / "workspace")
        self._settings = settings
        self._run_id = run_id
        self._container_name = f"sia-{run_id}-{uuid.uuid4().hex[:6]}"
        self._container = None  # docker.models.containers.Container

    async def setup(self) -> None:
        def _start() -> object:
            import docker
            from docker.errors import DockerException, ImageNotFound

            try:
                client = docker.from_env()
            except DockerException as err:
                raise SandboxUnavailable(f"docker daemon not reachable: {err}") from err
            try:
                client.images.get(self._settings.sandbox.image)
            except ImageNotFound:
                print(f"[sandbox] pulling image {self._settings.sandbox.image} ...")
                try:
                    client.images.pull(self._settings.sandbox.image)
                except DockerException as err:
                    raise SandboxUnavailable(f"image pull failed: {err}") from err
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
            return client.containers.run(
                self._settings.sandbox.image,
                command=["sleep", "infinity"],
                name=self._container_name,
                detach=True,
                auto_remove=True,
                working_dir=_WORKSPACE_MOUNT,
                mounts=[
                    docker.types.Mount(
                        target=_WORKSPACE_MOUNT, source=str(self.workspace_dir.resolve()), type="bind"
                    )
                ],
            )

        try:
            self._container = await asyncio.get_running_loop().run_in_executor(_pool, _start)
        except SandboxUnavailable:
            raise
        except Exception as err:
            raise SandboxUnavailable(str(err)) from err

    async def exec(self, cmd: str, *, timeout_seconds: int | None = None) -> ExecResult:
        """Run a command and preserve Docker's REAL exit code.

        On timeout the disposable container is killed - this is the documented
        termination guarantee (the container exists for this run only).
        """
        if self._container is None:
            raise RuntimeError("sandbox not set up; call setup() first")
        timeout = timeout_seconds or self._settings.sandbox.timeout_seconds

        def _exec() -> tuple[int | None, bytes, bytes]:
            result = self._container.exec_run(  # type: ignore[union-attr]
                ["bash", "-lc", cmd], workdir=_WORKSPACE_MOUNT, demux=True
            )
            out, err = result.output or (b"", b"")
            return result.exit_code, out or b"", err or b""

        started = time.monotonic()
        future = asyncio.get_running_loop().run_in_executor(_pool, _exec)
        timed_out = False
        try:
            exit_code, stdout_b, stderr_b = await asyncio.wait_for(future, timeout=timeout)
        except TimeoutError:
            # Terminate the underlying processes: kill the disposable container.
            await self._kill_container()
            stdout_b, stderr_b = b"", b"sandbox exec timed out; container terminated"
            exit_code = 124
            timed_out = True
        duration_ms = int((time.monotonic() - started) * 1000)
        return ExecResult(
            cmd=cmd,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            exit_code=exit_code if exit_code is not None else 1,
            duration_ms=duration_ms,
            timed_out=timed_out,
        )

    async def _kill_container(self) -> None:
        if self._container is None:
            return

        def _kill() -> None:
            try:
                self._container.kill()  # type: ignore[union-attr]
            except Exception as err:  # noqa: BLE001 - best effort; auto_remove cleans up
                print(f"[sandbox] container kill warning: {err}")

        await asyncio.get_running_loop().run_in_executor(_pool, _kill)

    async def teardown(self) -> None:
        if self._container is None:
            return

        def _stop() -> None:
            try:
                self._container.stop(timeout=5)  # type: ignore[union-attr]
            except Exception as err:  # noqa: BLE001 - best-effort cleanup; container may be gone
                print(f"[sandbox] teardown warning: {err}")

        await asyncio.get_running_loop().run_in_executor(_pool, _stop)
        self._container = None
