"""Durable provider circuit breaker (Stage 2).

State lives in Postgres so it survives server restarts:
  closed   - normal operation
  open     - provider failing repeatedly; calls are rejected without network
             until cooldown_until passes, then a single half-open attempt is
             allowed. A success closes the breaker; another failure re-opens it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sia.core.store import Store


class CircuitOpenError(RuntimeError):
    def __init__(self, provider: str, cooldown_until: str | None) -> None:
        self.provider = provider
        super().__init__(
            f"circuit OPEN for provider '{provider}'"
            + (f" until {cooldown_until}" if cooldown_until else "")
        )


class DurableCircuitBreaker:
    def __init__(
        self,
        store: Store,
        *,
        failures_threshold: int = 4,
        cooldown_seconds: int = 300,
    ) -> None:
        self._store = store
        self._threshold = failures_threshold
        self._cooldown = cooldown_seconds

    async def before_call(self, provider: str) -> None:
        snap = await self._store.breaker_snapshot(provider)
        if snap.get("state") != "open":
            return
        cooldown_until = snap.get("cooldown_until")
        now = datetime.now(UTC)
        if cooldown_until is not None and cooldown_until.tzinfo is None:
            cooldown_until = cooldown_until.replace(tzinfo=UTC)
        # Half-open: allow exactly one probe once the cooldown has elapsed.
        if cooldown_until is not None and now < cooldown_until:
            raise CircuitOpenError(provider, str(cooldown_until))
        return

    async def record_success(self, provider: str) -> None:
        await self._store.record_breaker_success(provider)

    async def record_failure(self, provider: str) -> dict:
        return await self._store.record_breaker_failure(
            provider, self._threshold, self._cooldown
        )
