"""
Broadcasting events to every connected browser over WebSockets.

Most of the API runs in worker threads (plain `def` endpoints), while
WebSockets live on the asyncio event loop. Threads call `publish()`, which
only puts the event on a thread-safe queue; one async task on the loop drains
the queue and sends to every socket. No thread ever touches a socket.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import time
from typing import Any, Dict, Set

log = logging.getLogger(__name__)


class EventHub:
    def __init__(self) -> None:
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._sockets: Set[Any] = set()

    def publish(self, kind: str, **data: Any) -> None:
        """Safe to call from any thread."""
        self._queue.put({"type": kind, "at": time.time(), **data})

    async def connect(self, ws) -> None:
        await ws.accept()
        self._sockets.add(ws)

    def disconnect(self, ws) -> None:
        self._sockets.discard(ws)

    @property
    def clients(self) -> int:
        return len(self._sockets)

    async def pump(self, idle_s: float = 0.2) -> None:
        """Run forever on the event loop, forwarding queued events."""
        while True:
            sent = await self.flush()
            if not sent:
                await asyncio.sleep(idle_s)

    async def flush(self) -> int:
        count = 0
        while True:
            try:
                event = self._queue.get_nowait()
            except queue.Empty:
                return count
            message = json.dumps(event, default=str)
            for ws in list(self._sockets):
                try:
                    await ws.send_text(message)
                except Exception:
                    # closed tab or dropped connection
                    self.disconnect(ws)
            count += 1
