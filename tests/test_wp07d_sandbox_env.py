"""WP-07D — the agent's shell must not inherit the host environment.

`LocalSandbox.exec` passed no `env=`, so `create_subprocess_shell` handed the
agent every variable the server process held. Demonstrated before the fix, using
exactly the call an agent makes with its `run_cmd` grant:

    agent sees: ['ANTHROPIC_API_KEY', 'CLAUDE_CODE_MESSAGING_TOKEN', 'SIA_ACCESS_TOKEN']
    agent reads: sk-ant-PROOF-OF-LEAK-abcdef123456

`WP-07B` stopped the `.env` *file* reaching the workspace. This is the same
secrets reaching the same agent through `printenv` instead of `read_file` — and
`WP-07B`'s tests would all still pass with this hole open, because they only
inspect the filesystem.

These tests assert from the sandbox's own output, not from reading the source.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from sia.sandbox.base import ALLOWED_SANDBOX_ENV, sandbox_env
from sia.sandbox.local import LocalSandbox

SECRETS = {
    "ANTHROPIC_API_KEY": "sk-ant-must-not-leak-000",
    "OPENCODE_API_KEY": "sk-opencode-must-not-leak-000",
    "SIA_ACCESS_TOKEN": "shared-token-must-not-leak",
    "SIA_DATABASE_URL": "postgresql://sia:password@localhost:5434/sia",
    "AWS_SECRET_ACCESS_KEY": "aws-must-not-leak",
}


@pytest.fixture
def host_secrets(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for key, value in SECRETS.items():
        monkeypatch.setenv(key, value)
    return SECRETS


def test_builder_drops_secrets_and_keeps_essentials(host_secrets: dict) -> None:
    env = sandbox_env()
    for key in host_secrets:
        assert key not in env, f"{key} survived into the sandbox environment"

    # Over-tightening is its own failure: strip these and every command dies
    # with an error that looks nothing like "your environment is too small".
    assert env.get("PATH"), "PATH is mandatory on every platform"
    if sys.platform == "win32":
        for required in ("SYSTEMROOT", "COMSPEC", "PATHEXT"):
            assert env.get(required), f"{required} is mandatory on Windows"


def test_allowlist_contains_no_credential_shaped_names() -> None:
    for name in ALLOWED_SANDBOX_ENV:
        upper = name.upper()
        assert "KEY" not in upper
        assert "TOKEN" not in upper
        assert "SECRET" not in upper
        assert "PASSWORD" not in upper


@pytest.mark.asyncio
async def test_agent_shell_cannot_read_host_secrets(
    tmp_path: Path, host_secrets: dict
) -> None:
    """The acceptance criterion: dump the environment *through the sandbox*."""
    sb = LocalSandbox(workspace_dir=tmp_path / "ws")
    await sb.setup()
    try:
        result = await sb.exec(
            'python -c "import os,json;print(json.dumps(dict(os.environ)))"'
        )
        assert result.exit_code == 0, f"probe failed: {result.stderr}"
        seen = result.stdout

        for key, value in host_secrets.items():
            assert key not in seen, f"{key} name visible to the agent"
            assert value not in seen, f"{key} VALUE readable by the agent"
    finally:
        await sb.teardown()


@pytest.mark.asyncio
async def test_ordinary_commands_still_work(tmp_path: Path, host_secrets: dict) -> None:
    """A locked-down environment that breaks builds is a worse bug than the leak."""
    sb = LocalSandbox(workspace_dir=tmp_path / "ws")
    await sb.setup()
    try:
        result = await sb.exec('python -c "print(1 + 1)"')
        assert result.exit_code == 0, f"python broke: {result.stderr}"
        assert result.stdout.strip() == "2"

        # File tools and git both matter for a repository task.
        written = await sb.exec('python -c "open(\'probe.txt\',\'w\').write(\'ok\')"')
        assert written.exit_code == 0, f"file write broke: {written.stderr}"
        assert (tmp_path / "ws" / "probe.txt").read_text() == "ok"
    finally:
        await sb.teardown()


def test_docker_sandbox_still_passes_no_environment() -> None:
    """DockerSandbox was never affected - pin it so it stays that way.

    `containers.run(...)` receives no `environment=`, so the container gets only
    the image's own environment. This is a source-level pin because spinning a
    real container in the offline suite is not worth the cost.
    """
    source = Path("src/sia/sandbox/docker_sandbox.py").read_text(encoding="utf-8")
    run_call = source.split("containers.run(")[1].split(")")[0]
    assert "environment" not in run_call, (
        "DockerSandbox now passes an environment into the container - review it"
    )


def test_no_leak_via_shell_expansion(tmp_path: Path, host_secrets: dict) -> None:
    """A shell can expand variables even when the child cannot import Python."""

    async def run() -> str:
        sb = LocalSandbox(workspace_dir=tmp_path / "ws2")
        await sb.setup()
        try:
            probe = (
                "echo %ANTHROPIC_API_KEY%"
                if sys.platform == "win32"
                else "echo $ANTHROPIC_API_KEY"
            )
            return (await sb.exec(probe)).stdout
        finally:
            await sb.teardown()

    out = asyncio.run(run())
    assert host_secrets["ANTHROPIC_API_KEY"] not in out
    assert os.environ.get("ANTHROPIC_API_KEY") not in out.strip().splitlines()
