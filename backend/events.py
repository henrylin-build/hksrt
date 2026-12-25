"""Thread-safe Server-Sent Events (SSE) pub/sub broadcaster."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Optional


class EventHub:
    """Thread-safe pub/sub broadcaster feeding Server-Sent Events (SSE) clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = json.dumps({"type": event_type, "data": payload}, ensure_ascii=False)
        with self._lock:
            subs = list(self._subscribers)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        for q in subs:
            try:
                loop.call_soon_threadsafe(self._safe_put, q, msg)
            except Exception:
                pass

    @staticmethod
    def _safe_put(q: asyncio.Queue, msg: str) -> None:
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            try:
                q.get_nowait()
                q.put_nowait(msg)
            except Exception:
                pass
