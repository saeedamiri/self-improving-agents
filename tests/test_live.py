"""Live tests: real providers and Docker. Run explicitly with `pytest -m live`.

Skipped automatically when credentials/daemon are missing.
"""

import os

import pytest

from sia.config import load_settings
from sia.llm.client import LLMClient
from sia.schemas import ChatMessage

pytestmark = pytest.mark.live


def _has_key(env: str) -> bool:
    return bool(os.environ.get(env))


async def test_zen_free_model_live():
    settings = load_settings()
    if not settings.resolve_api_key("zen"):
        pytest.skip("no OpenCode Zen key")
    client = LLMClient(settings)
    resp = await client.complete([ChatMessage(role="user", content="Say 'pong'.")])
    assert resp.content.strip()
    print(f"\nzen/{resp.model}: {resp.content!r} ({resp.latency_ms}ms, {resp.usage.total_tokens} tok)")


async def test_openai_live():
    if not _has_key("OPENAI_API_KEY"):
        pytest.skip("no OpenAI key")
    settings = load_settings()
    settings.roles["default"] = settings.roles.get("planner") or settings.roles["default"]
    client = LLMClient(settings)
    resp = await client.complete([ChatMessage(role="user", content="Say 'pong'.")])
    assert resp.content.strip()


async def test_docker_sandbox_live():
    import shutil

    from sia.sandbox.base import create_sandbox

    if not shutil.which("docker"):
        pytest.skip("docker CLI not found")
    settings = load_settings()
    box, _workspace = await create_sandbox(settings, run_id="live-test")
    try:
        result = await box.exec("python -c 'print(2 + 3)'")
        assert result.ok, result.stderr
        assert "5" in result.stdout
    finally:
        await box.teardown()
