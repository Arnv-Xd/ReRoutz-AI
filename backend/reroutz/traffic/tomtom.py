"""
Client for the TomTom Traffic Flow "flowSegmentData" endpoint.

Free tier friendly: every response is cached for a few minutes, there is a
daily call budget, and after a 403/429 the client stops calling TomTom for a
while (simple circuit breaker) so the app falls back to simulated traffic.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from typing import Callable, Optional

import requests

from .cache import TTLCache
from .models import SegmentReading

log = logging.getLogger(__name__)

FLOW_URL = "https://api.tomtom.com/traffic/services/4/flowSegmentData/absolute/{zoom}/json"
INCIDENTS_URL = "https://api.tomtom.com/traffic/services/5/incidentDetails"
INCIDENT_FIELDS = (
    "{incidents{type,geometry{type,coordinates},properties{id,iconCategory,magnitudeOfDelay,"
    "events{description,code,iconCategory},startTime,endTime,from,to,length,delay,roadNumbers}}}"
)

# lower-importance roads only show up at higher zoom levels; 16 includes city streets
DEFAULT_ZOOM = 16


class TomTomUnavailable(Exception):
    pass


class TomTomClient:
    def __init__(
        self,
        api_key: str,
        daily_budget: int = 600,
        cache_ttl_s: float = 300,
        cooldown_s: float = 900,
        session: Optional[requests.Session] = None,
        clock: Callable[[], float] = time.time,
    ):
        if not api_key:
            raise ValueError("TomTom API key is empty")
        self.api_key = api_key
        self.daily_budget = daily_budget
        self.cooldown_s = cooldown_s
        self.session = session or requests.Session()
        self._clock = clock
        self._cache: TTLCache[SegmentReading] = TTLCache(cache_ttl_s, clock=clock)
        self._lock = threading.Lock()
        self._calls_today = 0
        self._day = self._today()
        self._blocked_until = 0.0

    # ------------------------------------------------------------ bookkeeping
    def _today(self) -> dt.date:
        return dt.datetime.fromtimestamp(self._clock()).date()

    def _take_budget(self) -> None:
        with self._lock:
            if self._today() != self._day:
                self._day, self._calls_today = self._today(), 0
            if self._clock() < self._blocked_until:
                raise TomTomUnavailable("cooling down after an API error")
            if self._calls_today >= self.daily_budget:
                raise TomTomUnavailable("daily TomTom budget used up")
            self._calls_today += 1

    def _trip(self, reason: str) -> None:
        log.warning("TomTom disabled for %ss: %s", self.cooldown_s, reason)
        with self._lock:
            self._blocked_until = self._clock() + self.cooldown_s

    @property
    def calls_today(self) -> int:
        return self._calls_today

    @property
    def available(self) -> bool:
        return self._clock() >= self._blocked_until and self._calls_today < self.daily_budget

    # ------------------------------------------------------------ requests
    def flow_segment(self, lat: float, lon: float, zoom: int = DEFAULT_ZOOM) -> SegmentReading:
        key = (round(lat, 4), round(lon, 4), zoom)   # ~11 m grid
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        self._take_budget()
        try:
            resp = self.session.get(
                FLOW_URL.format(zoom=zoom),
                params={"point": f"{lat},{lon}", "unit": "KMPH", "key": self.api_key},
                timeout=5,
            )
        except requests.RequestException as exc:
            raise TomTomUnavailable(f"network error: {exc}") from exc

        if resp.status_code in (403, 429):
            self._trip(f"HTTP {resp.status_code}")
            raise TomTomUnavailable(f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise TomTomUnavailable(f"HTTP {resp.status_code}")

        reading = self._parse_flow(resp.json())
        self._cache.put(key, reading)
        return reading

    def _parse_flow(self, payload: dict) -> SegmentReading:
        seg = payload.get("flowSegmentData")
        if not seg:
            raise TomTomUnavailable("response has no flowSegmentData")
        return SegmentReading(
            current_speed_kph=float(seg.get("currentSpeed", 0.0)),
            free_flow_speed_kph=float(seg.get("freeFlowSpeed", 0.0)),
            confidence=float(seg.get("confidence", 0.0)),
            road_closed=bool(seg.get("roadClosure", False)),
            source="tomtom",
            fetched_at=self._clock(),
        )

    def incidents(self, bbox: tuple) -> list:
        """Current incidents inside bbox = (min_lon, min_lat, max_lon, max_lat).

        Uses the Incident Details v5 endpoint; one call covers the whole area,
        so polling every few minutes stays well inside the free tier.
        """
        self._take_budget()
        try:
            resp = self.session.get(
                INCIDENTS_URL,
                params={
                    "bbox": ",".join(f"{v:.6f}" for v in bbox),
                    "fields": INCIDENT_FIELDS,
                    "language": "en-GB",
                    "timeValidityFilter": "present",
                    "key": self.api_key,
                },
                timeout=10,
            )
        except requests.RequestException as exc:
            raise TomTomUnavailable(f"network error: {exc}") from exc
        if resp.status_code in (403, 429):
            self._trip(f"HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise TomTomUnavailable(f"HTTP {resp.status_code}")
        return resp.json().get("incidents") or []
