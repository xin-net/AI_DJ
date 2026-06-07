from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any


class SessionEventHub:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def subscribe(self, session_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        async with self._lock:
            self._subscribers[session_id].add(q)
        return q

    async def unsubscribe(self, session_id: str, queue: asyncio.Queue) -> None:
        async with self._lock:
            if session_id in self._subscribers:
                self._subscribers[session_id].discard(queue)
                if not self._subscribers[session_id]:
                    self._subscribers.pop(session_id, None)

    async def publish(self, session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._subscribers.get(session_id, set()))
        for q in targets:
            await q.put({"event": event_type, "data": payload})

