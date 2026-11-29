"""In-memory pub/sub for live event streaming to WebSocket clients."""

from __future__ import annotations

import asyncio


class EventBroker:
    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, run_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.setdefault(run_id, set()).add(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue) -> None:
        queues = self._subs.get(run_id)
        if queues:
            queues.discard(queue)
            if not queues:
                self._subs.pop(run_id, None)

    async def publish(self, run_id: str, event: dict) -> None:
        for queue in list(self._subs.get(run_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # slow consumer: drop oldest pressure valve
                pass
