"""Shared test doubles."""

from __future__ import annotations

from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class FakeLLM:
    """Scripted stand-in for LLMClient: pops one response per structured call."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def complete_structured(
        self,
        schema: type[T],
        messages: list,
        *,
        role: str = "default",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> T:
        self.calls.append((schema.__name__, role))
        if not self.responses:
            raise AssertionError(f"FakeLLM exhausted; unexpected call for {schema.__name__}")
        data = self.responses.pop(0)
        return schema.model_validate(data)

    async def complete(self, *args, **kwargs):  # pragma: no cover - not used by agents yet
        raise AssertionError("plain completion not expected in this test")


class FakeStore:
    """In-memory Store double covering the methods the orchestrator uses."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.messages: list[dict] = []

    async def create_run(self, run_id: str, goal: str = "") -> None:
        self.runs[run_id] = {"id": run_id, "goal": goal, "status": "created"}

    async def set_run_status(self, run_id: str, status: str) -> None:
        self.runs[run_id]["status"] = status

    async def add_message(self, envelope, run_id: str) -> None:
        self.messages.append({"run_id": run_id, "type": envelope.type})

    # -- Stage 2 session persistence shims ------------------------------------

    async def load_session(self, **kwargs) -> list[tuple[str, str]]:
        return []

    async def append_session_messages(self, **kwargs) -> None:
        return None

    # -- Stage 2 breaker shims --------------------------------------------------

    async def breaker_snapshot(self, provider: str) -> dict:
        return {"provider": provider, "consecutive_failures": 0,
                "state": "closed", "opened_at": None, "cooldown_until": None}

    async def record_breaker_failure(self, provider: str, threshold: int = 4,
                                     cooldown_seconds: int = 300) -> dict:
        return await self.breaker_snapshot(provider)

    async def record_breaker_success(self, provider: str) -> dict:
        return await self.breaker_snapshot(provider)
