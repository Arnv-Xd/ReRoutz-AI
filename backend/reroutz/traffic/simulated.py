"""
Rule-based traffic estimate used when there is no TomTom key, the daily
budget is spent, or TomTom is down.

It is an estimate, not a measurement: congestion depends on the hour, the
day of the week and the road class, plus a small fixed per-road variation so
that neighbouring roads don't all look identical. Readings it produces are
tagged source="simulated" and the UI shows that.
"""

from __future__ import annotations

import datetime as dt
import zlib
from typing import Optional

from .models import SegmentReading

# Share of the worst-case slowdown reached at each hour (weekday), shaped
# around Bengaluru's morning and evening peaks.
HOURLY_PROFILE = [
    0.05, 0.05, 0.05, 0.05, 0.05, 0.10,   # 00-05
    0.20, 0.45, 0.75, 0.95, 0.90, 0.70,   # 06-11
    0.60, 0.60, 0.55, 0.60, 0.75, 0.90,   # 12-17
    1.00, 1.00, 0.85, 0.60, 0.35, 0.15,   # 18-23
]
WEEKEND_FACTOR = 0.7

# How badly each road class jams at the worst hour (0..1 congestion).
CLASS_PEAK = {
    "motorway": 0.55,
    "trunk": 0.70,
    "primary": 0.70,
    "secondary": 0.65,
    "tertiary": 0.55,
    "unclassified": 0.40,
    "residential": 0.35,
    "living_street": 0.25,
}
DEFAULT_PEAK = 0.45


def road_class(edge_data: dict) -> str:
    hw = edge_data.get("highway", "unclassified")
    if isinstance(hw, list):
        hw = hw[0] if hw else "unclassified"
    return str(hw).replace("_link", "")


def free_flow_kph(edge_data: dict) -> float:
    speed = edge_data.get("speed_kph")
    try:
        return max(5.0, float(speed))
    except (TypeError, ValueError):
        return 30.0


class SimulatedTraffic:
    def __init__(self, jitter: float = 0.08):
        self.jitter = jitter

    def congestion(self, edge_data: dict, when: dt.datetime, edge_id=None) -> float:
        profile = HOURLY_PROFILE[when.hour]
        if when.weekday() >= 5:
            profile *= WEEKEND_FACTOR
        level = CLASS_PEAK.get(road_class(edge_data), DEFAULT_PEAK) * profile
        if edge_id is not None:
            # stable pseudo-random offset per road in [-jitter, +jitter]
            h = zlib.crc32(repr(edge_id).encode()) / 0xFFFFFFFF
            level += (h * 2 - 1) * self.jitter * profile
        return min(0.9, max(0.0, level))

    def reading(self, edge_data: dict, when: Optional[dt.datetime] = None, edge_id=None) -> SegmentReading:
        when = when or dt.datetime.now()
        free = free_flow_kph(edge_data)
        current = free * (1.0 - self.congestion(edge_data, when, edge_id))
        return SegmentReading(
            current_speed_kph=round(current, 1),
            free_flow_speed_kph=round(free, 1),
            confidence=1.0,
            road_closed=False,
            source="simulated",
            fetched_at=when.timestamp(),
        )
