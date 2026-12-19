"""In-process async pub/sub EventBus for real-time Server-Sent Events (SSE)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, AsyncIterator


class EventBus:
    """Broadcasts JSON events to all connected SSE clients."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._lock = asyncio.Lock()

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        envelope = {
            "type": event_type,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": payload,
        }
        serialized = json.dumps(envelope, default=str)
        async with self._lock:
            dead: list[asyncio.Queue[str]] = []
            for queue in self._subscribers:
                try:
                    queue.put_nowait(serialized)
                except asyncio.QueueFull:
                    dead.append(queue)
            for queue in dead:
                self._subscribers.discard(queue)

    async def subscribe(
        self,
        heartbeat_seconds: float | None = None,
    ) -> AsyncIterator[str | None]:
        """Yield serialized JSON events.

        When heartbeat_seconds is set, yields None whenever no event arrives
        within that interval, keeping the subscription alive across timeouts.
        """
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        async with self._lock:
            self._subscribers.add(queue)
        try:
            while True:
                if heartbeat_seconds is None:
                    data = await queue.get()
                    yield data
                else:
                    try:
                        data = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                        yield data
                    except asyncio.TimeoutError:
                        yield None
        finally:
            async with self._lock:
                self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


event_bus = EventBus()
