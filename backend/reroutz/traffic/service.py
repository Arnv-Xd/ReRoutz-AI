"""
Traffic speeds for graph edges: live from TomTom when possible, simulated
otherwise. Everything else in ReRoutz asks this service, never TomTom directly.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Callable, Dict, Iterable, List, Optional

from reroutz.graph.store import EdgeKey, GraphStore

from .models import SegmentReading
from .simulated import SimulatedTraffic, road_class
from .tomtom import TomTomClient, TomTomUnavailable

log = logging.getLogger(__name__)

MAJOR_ROADS = {"motorway", "trunk", "primary", "secondary"}


class TrafficService:
    def __init__(
        self,
        store: GraphStore,
        live: Optional[TomTomClient] = None,
        simulated: Optional[SimulatedTraffic] = None,
        on_reading: Optional[Callable[[EdgeKey, SegmentReading], None]] = None,
    ):
        self.store = store
        self.live = live
        self.simulated = simulated or SimulatedTraffic()
        self.on_reading = on_reading

    @property
    def mode(self) -> str:
        if self.live is None:
            return "simulated"
        return "live" if self.live.available else "simulated (live paused)"

    def _midpoint(self, u: int, v: int):
        (lat1, lon1), (lat2, lon2) = self.store.node_latlon(u), self.store.node_latlon(v)
        return (lat1 + lat2) / 2, (lon1 + lon2) / 2

    def edge_reading(self, edge: EdgeKey, when: Optional[dt.datetime] = None, allow_live: bool = True) -> SegmentReading:
        u, v, key = edge
        data = self.store.G.edges[u, v, key]
        reading = None
        if allow_live and self.live is not None and when is None:
            try:
                reading = self.live.flow_segment(*self._midpoint(u, v))
            except TomTomUnavailable as exc:
                log.debug("live reading failed for %s: %s", edge, exc)
        if reading is None:
            reading = self.simulated.reading(data, when, edge_id=edge)
        if self.on_reading is not None:
            try:
                self.on_reading(edge, reading)
            except Exception:  # storage problems must never break routing
                log.exception("could not record traffic reading")
        return reading

    def travel_time_s(self, edge: EdgeKey, reading: SegmentReading) -> float:
        data = self.store.G.edges[edge]
        if reading.road_closed or reading.current_speed_kph <= 0.5:
            return float("inf")
        return float(data.get("length", 0.0)) / (reading.current_speed_kph / 3.6)

    def travel_time_overrides(
        self, edges: Iterable[EdgeKey], when: Optional[dt.datetime] = None, live_limit: int = 30
    ) -> Dict[EdgeKey, float]:
        """Current travel time for each edge, for GraphStore.weight_fn(overrides=...).

        Only the first `live_limit` major roads use TomTom; the rest are
        simulated, so a single plan can't burn the daily budget.
        """
        edges = list(edges)
        edges.sort(key=lambda e: road_class(self.store.G.edges[e]) not in MAJOR_ROADS)
        out: Dict[EdgeKey, float] = {}
        for i, e in enumerate(edges):
            reading = self.edge_reading(e, when, allow_live=i < live_limit)
            out[e] = self.travel_time_s(e, reading)
        return out

    def readings_around(
        self, lat: float, lon: float, radius_m: float = 800, major_only: bool = True, live_limit: int = 20
    ) -> List[dict]:
        """Congestion of roads near a point, for the map overlay."""
        sub = self.store.local_subgraph(lat, lon, radius_m)
        edges = [
            (u, v, k) for u, v, k, d in sub.edges(keys=True, data=True)
            if not major_only or road_class(d) in MAJOR_ROADS
        ]
        out = []
        for i, e in enumerate(edges):
            r = self.edge_reading(e, allow_live=i < live_limit)
            out.append({
                "edge": list(e),
                "coordinates": self.store.path_coords([e[0], e[1]]),
                "road": self.store.road_name(e[0], e[1]),
                **r.to_dict(),
            })
        return out
