"""Deployer: packages an approved workspace into a deployable artifact.

Modes (settings.deploy.mode):
- off        : deployment disabled; emits deploy.skipped
- dry_run    : reports what would be packaged, no side effects
- local_copy : zips the workspace to runs/<id>/artifact.zip and copies it
               into settings.deploy.target_dir when that directory exists

Deployment only ever runs after explicit human approval - the orchestrator
guarantees this by construction.
"""

from __future__ import annotations

import shutil
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sia.config import Settings

Emitter = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class DeployResult:
    ok: bool
    mode: str
    message: str = ""
    artifact_path: str | None = None
    files: list[str] = field(default_factory=list)


def _workspace_files(workspace_dir: Path) -> list[Path]:
    return sorted(p for p in workspace_dir.rglob("*") if p.is_file())


def _zip_workspace(workspace_dir: Path, zip_path: Path) -> int:
    files = _workspace_files(workspace_dir)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file in files:
            zf.write(file, arcname=str(file.relative_to(workspace_dir)))
    return len(files)


async def deploy(
    settings: Settings,
    run_id: str,
    workspace_dir: Path,
    *,
    emit: Emitter,
) -> DeployResult:
    mode = settings.deploy.mode
    await emit("deploy.started", run_id=run_id, mode=mode)

    if mode == "off":
        result = DeployResult(ok=True, mode=mode, message="deployment disabled in settings")
        await emit("deploy.completed", **_event_fields(result))
        return result

    files = [str(p.relative_to(workspace_dir)) for p in _workspace_files(workspace_dir)]

    if mode == "dry_run":
        total_kb = sum(p.stat().st_size for p in _workspace_files(workspace_dir)) // 1024
        result = DeployResult(
            ok=True,
            mode=mode,
            message=f"DRY RUN: would package {len(files)} file(s), ~{total_kb} KB. "
                    f"Set deploy.mode=local_copy to actually package and copy.",
            files=files,
        )
        await emit("deploy.completed", **_event_fields(result))
        return result

    # local_copy
    zip_path = Path(settings.run_root) / run_id / "artifact.zip"
    try:
        count = _zip_workspace(workspace_dir, zip_path)
    except OSError as err:
        result = DeployResult(ok=False, mode=mode, message=f"packaging failed: {err}")
        await emit("deploy.failed", error=result.message)
        return result

    copied_to: str | None = None
    target = settings.deploy.target_dir
    if target:
        target_path = Path(target)
        if target_path.is_dir():
            dest = target_path / zip_path.name
            shutil.copy2(zip_path, dest)
            copied_to = str(dest)
        else:
            await emit(
                "deploy.failed",
                error=f"deploy.target_dir '{target}' does not exist or is not a directory",
            )
            result = DeployResult(
                ok=False,
                mode=mode,
                message=f"packaged {count} file(s) but target_dir missing",
                artifact_path=str(zip_path),
                files=files,
            )
            return result

    result = DeployResult(
        ok=True,
        mode=mode,
        message=f"packaged {count} file(s)" + (f", copied to {copied_to}" if copied_to else ""),
        artifact_path=str(zip_path),
        files=files,
    )
    await emit("deploy.completed", **_event_fields(result))
    return result


def _event_fields(result: DeployResult) -> dict[str, Any]:
    return {
        "mode": result.mode,
        "ok": result.ok,
        "message": result.message,
        "artifact": result.artifact_path,
    }
