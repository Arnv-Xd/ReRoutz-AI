"""
Road capacity and congestion-dependent travel time.

Capacity comes from the OSM road class and lane count. Travel time follows
the BPR (Bureau of Public Roads) volume-delay function

    t(x) = t0 * (1 + alpha * (x / c) ** beta)

where t0 is the free-flow time, x the flow (vehicles/hour) and c the
capacity. Going the other way, a live speed reading tells us roughly how
much traffic is already on a road, which is what the diverted traffic adds to.

The per-lane capacities below are planning assumptions in passenger car
units per hour, not measured Bengaluru values. They are listed in the report
and tested in the sensitivity experiment.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable

from reroutz.graph.store import EdgeKey, GraphStore
from reroutz.traffic.simulated import free_flow_kph, road_class

# The classic BPR values (alpha 0.15) come from US highways and say a road at
# capacity is only 15% slower than an empty one. Signalised city roads lose
# far more: Bengaluru arterials at rush hour run well under half their free
# speed. alpha = 1.0 means a road at capacity takes twice its free-flow time,
# which keeps "slow" and "over capacity" from meaning the same thing. It is a
# modelling assumption and is varied in the sensitivity experiment.
ALPHA = 1.0
BETA = 4.0

LANE_CAPACITY_PCU = {
    "motorway": 2000,
    "trunk": 1800,
    "primary": 1500,
    "secondary": 1200,
    "tertiary": 900,
    "unclassified": 600,
    "residential": 400,
    "living_street": 200,
}
DEFAULT_LANE_CAPACITY = 600

# lanes per direction when OSM has no `lanes` tag
DEFAULT_LANES = {"motorway": 3, "trunk": 2, "primary": 2, "secondary": 2}

# A road can't carry more vehicles per hour than its capacity: speeds slower
# than the capacity point mean a queue is forming, not that more cars are
# passing. So the load we infer from a speed reading stops at capacity.
MAX_INFERRED_VC = 1.0


def lanes_per_direction(edge_data: dict) -> int:
    raw = edge_data.get("lanes")
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    lanes = None
    if raw is not None:
        try:
            # tags like "2;3" or "2.5" show up in OSM
            lanes = float(str(raw).split(";")[0])
        except ValueError:
            lanes = None
    if lanes is None:
        return DEFAULT_LANES.get(road_class(edge_data), 1)
    oneway = edge_data.get("oneway", False)
    if not oneway:
        # OSM `lanes` counts both directions on two-way roads
        lanes /= 2
    return max(1, int(round(lanes)))


def capacity_vph(edge_data: dict) -> float:
    per_lane = LANE_CAPACITY_PCU.get(road_class(edge_data), DEFAULT_LANE_CAPACITY)
    return float(per_lane * lanes_per_direction(edge_data))


def bpr_time(t0: float, flow: float, capacity: float, alpha: float = ALPHA, beta: float = BETA) -> float:
    return t0 * (1.0 + alpha * (max(flow, 0.0) / capacity) ** beta)


def bpr_integral(t0: float, flow: float, capacity: float, alpha: float = ALPHA, beta: float = BETA) -> float:
    """Integral of the BPR curve from 0 to flow (used by user-equilibrium checks)."""
    x = max(flow, 0.0)
    return t0 * (x + alpha * capacity / (beta + 1) * (x / capacity) ** (beta + 1))


def flow_from_speed(current_kph: float, free_kph: float, capacity: float,
                    alpha: float = ALPHA, beta: float = BETA) -> float:
    """Invert BPR: the flow that would slow free_kph down to current_kph."""
    if current_kph <= 0 or free_kph <= 0:
        return capacity * MAX_INFERRED_VC
    ratio = free_kph / current_kph           # = t / t0
    if ratio <= 1.0:
        return 0.0
    vc = ((ratio - 1.0) / alpha) ** (1.0 / beta)
    return capacity * min(vc, MAX_INFERRED_VC)


@dataclass
class EdgeState:
    edge: EdgeKey
    length_m: float
    t0: float            # free-flow travel time, seconds
    capacity: float      # vehicles/hour
    base_flow: float     # traffic already on the road, vehicles/hour

    def time_at(self, extra_flow: float = 0.0) -> float:
        return bpr_time(self.t0, self.base_flow + extra_flow, self.capacity)

    def marginal_time(self, extra_flow: float = 0.0) -> float:
        """d/dx of x*t(x): what one more vehicle costs everyone on this road."""
        x = self.base_flow + extra_flow
        return self.t0 * (1.0 + ALPHA * (BETA + 1) * (x / self.capacity) ** BETA)

    @property
    def vc_ratio(self) -> float:
        return self.base_flow / self.capacity


def edge_state(store: GraphStore, edge: EdgeKey, reading=None) -> EdgeState:
    data = store.G.edges[edge]
    length = float(data.get("length", 0.0))
    free = free_flow_kph(data)
    cap = capacity_vph(data)
    base = 0.0
    if reading is not None:
        free = reading.free_flow_speed_kph or free
        base = flow_from_speed(reading.current_speed_kph, free, cap)
    t0 = length / (free / 3.6) if free > 0 else math.inf
    return EdgeState(edge=edge, length_m=length, t0=t0, capacity=cap, base_flow=base)


def edge_states(store: GraphStore, edges: Iterable[EdgeKey], traffic=None, when=None,
                live_limit: int = 30) -> Dict[EdgeKey, EdgeState]:
    """EdgeState for every edge, with current load taken from the traffic service when given."""
    edges = list(edges)
    if traffic is None:
        return {e: edge_state(store, e) for e in edges}
    out = {}
    # major roads first so the live budget goes where it matters
    edges.sort(key=lambda e: capacity_vph(store.G.edges[e]), reverse=True)
    for i, e in enumerate(edges):
        reading = traffic.edge_reading(e, when, allow_live=i < live_limit)
        out[e] = edge_state(store, e, reading)
    return out
