from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Generic, Hashable, Optional, Tuple, TypeVar

T = TypeVar("T")


class TTLCache(Generic[T]):
    """Small thread-safe cache where every entry expires after `ttl_s` seconds."""

    def __init__(self, ttl_s: float, max_items: int = 20_000, clock: Callable[[], float] = time.monotonic):
        self.ttl_s = ttl_s
        self.max_items = max_items
        self._clock = clock
        self._data: Dict[Hashable, Tuple[float, T]] = {}
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Optional[T]:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            stored_at, value = item
            if self._clock() - stored_at > self.ttl_s:
                del self._data[key]
                return None
            return value

    def put(self, key: Hashable, value: T) -> None:
        with self._lock:
            if len(self._data) >= self.max_items:
                # drop the oldest entry; fine for the sizes we deal with
                oldest = min(self._data, key=lambda k: self._data[k][0])
                del self._data[oldest]
            self._data[key] = (self._clock(), value)

    def __len__(self) -> int:
        return len(self._data)
