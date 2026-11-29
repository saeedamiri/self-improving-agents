"""Deployer unit tests (no LLM involved)."""

from pathlib import Path

from sia.config import DeployConfig, Settings
from sia.core.deployer import deploy


def _settings(tmp_path, **deploy_kwargs) -> Settings:
    s = Settings()
    s.run_root = tmp_path / "runs"
    s.deploy = DeployConfig(**deploy_kwargs)
    return s


async def _run_deploy(settings: Settings, tmp_path) -> tuple[list[dict], object]:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "app.py").write_text("print('hi')", encoding="utf-8")
    (workspace / "sub").mkdir(exist_ok=True)
    (workspace / "sub" / "data.txt").write_text("123", encoding="utf-8")

    events: list[dict] = []

    async def emit(event_type: str, **payload) -> None:
        events.append({"type": event_type, **payload})

    result = await deploy(settings, "run1", workspace, emit=emit)
    return events, result


async def test_off_mode_skips(tmp_path):
    settings = _settings(tmp_path, mode="off")
    events, result = await _run_deploy(settings, tmp_path)
    assert result.ok and result.mode == "off"
    assert [e["type"] for e in events] == ["deploy.started", "deploy.completed"]


async def test_dry_run_reports_without_artifact(tmp_path):
    settings = _settings(tmp_path, mode="dry_run")
    events, result = await _run_deploy(settings, tmp_path)
    assert result.ok and "DRY RUN" in result.message
    assert len(result.files) == 2
    assert not (tmp_path / "runs" / "run1" / "artifact.zip").exists()
    completed = next(e for e in events if e["type"] == "deploy.completed")
    assert completed["ok"] is True


async def test_local_copy_packages_zip(tmp_path):
    settings = _settings(tmp_path, mode="local_copy")
    events, result = await _run_deploy(settings, tmp_path)
    assert result.ok and result.artifact_path is not None
    zip_path = Path(result.artifact_path)
    assert zip_path.exists() and zip_path.stat().st_size > 0
    assert any(e["type"] == "deploy.completed" for e in events)


async def test_local_copy_to_missing_target_fails_cleanly(tmp_path):
    settings = _settings(tmp_path, mode="local_copy", target_dir=str(tmp_path / "nope"))
    events, result = await _run_deploy(settings, tmp_path)
    assert not result.ok
    assert "target_dir missing" in result.message or "does not exist" in result.message
    assert any(e["type"] == "deploy.failed" for e in events)
