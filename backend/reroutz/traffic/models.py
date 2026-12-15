from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class SegmentReading:
    current_speed_kph: float
    free_flow_speed_kph: float
    confidence: float          # 0..1, TomTom's own quality score (1.0 for simulated)
    road_closed: bool
    source: str                # "tomtom" or "simulated"
    fetched_at: float          # unix time

    @property
    def congestion(self) -> float:
        """0 = free flowing, 1 = standstill."""
        if self.road_closed:
            return 1.0
        if self.free_flow_speed_kph <= 0:
            return 0.0
        ratio = self.current_speed_kph / self.free_flow_speed_kph
        return round(min(1.0, max(0.0, 1.0 - ratio)), 3)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["congestion"] = self.congestion
        return d
