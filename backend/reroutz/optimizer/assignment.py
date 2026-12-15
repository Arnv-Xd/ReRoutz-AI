"""
Splitting diverted traffic across detours with the Frank-Wolfe algorithm.

Each closed road direction gives one origin-destination pair with a demand
(vehicles/hour) and a few candidate detours. We choose how much of the demand
goes on each detour.

Two objectives:

* "system"  - system optimum: minimise the total travel time of everyone on
              the affected roads, including the traffic that was already
              there. This is what a traffic controller wants.
* "user"    - user equilibrium: every driver picks the fastest detour for
              themselves (Wardrop). This is roughly what happens with no
              coordination, and is a useful comparison.

Frank-Wolfe on a fixed set of paths:
  1. start with everything on the fastest free-flow detour
  2. price every edge at the current flows (marginal cost for "system",
     plain travel time for "user") and find each pair's cheapest detour
  3. move part of the flow towards "everything on the cheapest detours",
     choosing how far with a line search on the objective
  4. repeat until the relative gap is small

Only the diverted flow is optimised; traffic already on the roads stays
where it is. That keeps the problem small and is stated as a limitation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from reroutz.graph.store import EdgeKey

from .candidates import Detour
from .capacity import EdgeState, bpr_integral


@dataclass
class ODDemand:
    origin: int
    destination: int
    demand_vph: float
    detours: List[Detour]


@dataclass
class AssignmentResult:
    path_flows: List[List[float]]          # per OD (same order as the input), per detour, vehicles/hour
    edge_flows: Dict[EdgeKey, float]       # extra (diverted) flow per edge
    iterations: int
    relative_gap: float
    history: List[float] = field(default_factory=list)

    def shares(self, od_index: int) -> List[float]:
        flows = self.path_flows[od_index]
        total = sum(flows)
        return [f / total if total > 0 else 0.0 for f in flows]


def _edge_flows(demands: List[ODDemand], flows: List[List[float]]) -> Dict[EdgeKey, float]:
    x: Dict[EdgeKey, float] = {}
    for od, per_path in zip(demands, flows):
        for detour, f in zip(od.detours, per_path):
            if f <= 0:
                continue
            for e in detour.edges:
                x[e] = x.get(e, 0.0) + f
    return x


def added_vehicle_hours(states: Dict[EdgeKey, EdgeState], extra: Dict[EdgeKey, float]) -> float:
    """Vehicle-hours (per hour) added by the diverted traffic.

    Counts the diverted vehicles' own travel time plus the extra delay they
    cause to traffic already on those roads. Roads the diversion doesn't use
    add nothing, so plans that use different roads compare fairly.
    """
    total = 0.0
    for e, add in extra.items():
        if add <= 0:
            continue
        st = states[e]
        total += (st.base_flow + add) * st.time_at(add) - st.base_flow * st.time_at(0.0)
    return total / 3600.0


def _objective(kind: str, states: Dict[EdgeKey, EdgeState], extra: Dict[EdgeKey, float]) -> float:
    if kind == "system":
        return added_vehicle_hours(states, extra)
    # Beckmann function for user equilibrium, measured from the base flow
    total = 0.0
    for e, add in extra.items():
        st = states[e]
        total += bpr_integral(st.t0, st.base_flow + add, st.capacity) - bpr_integral(st.t0, st.base_flow, st.capacity)
    return total


def _edge_price(kind: str, st: EdgeState, add: float) -> float:
    return st.marginal_time(add) if kind == "system" else st.time_at(add)


def _gradient_along(kind, states, x, dx) -> float:
    """Directional derivative of the objective at x in direction dx."""
    return sum(_edge_price(kind, states[e], x.get(e, 0.0)) * d for e, d in dx.items())


def _line_search(kind, states, x, dx, iters: int = 40) -> float:
    """Step in [0, 1] where the objective stops decreasing (bisection on the derivative)."""
    def at(step):
        return {e: x.get(e, 0.0) + step * dx.get(e, 0.0) for e in set(x) | set(dx)}

    if _gradient_along(kind, states, at(1.0), dx) <= 0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(iters):
        mid = (lo + hi) / 2
        if _gradient_along(kind, states, at(mid), dx) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def assign(
    demands: List[ODDemand],
    states: Dict[EdgeKey, EdgeState],
    kind: str = "system",
    max_iter: int = 200,
    gap_tol: float = 1e-4,
) -> AssignmentResult:
    if kind not in ("system", "user"):
        raise ValueError("kind must be 'system' or 'user'")
    # everything on the first (fastest free-flow) detour
    flows = [[od.demand_vph if i == 0 else 0.0 for i in range(len(od.detours))] for od in demands]
    x = _edge_flows(demands, flows)
    history = [_objective(kind, states, x)]
    gap = 1.0
    it = 0

    for it in range(1, max_iter + 1):
        path_costs = [
            [sum(_edge_price(kind, states[e], x.get(e, 0.0)) for e in p.edges) for p in od.detours]
            for od in demands
        ]
        # all-or-nothing on the currently cheapest detour of every pair
        target = []
        for od, costs in zip(demands, path_costs):
            if not costs:
                target.append([])
                continue
            best = min(range(len(costs)), key=costs.__getitem__)
            target.append([od.demand_vph if i == best else 0.0 for i in range(len(costs))])

        current = sum(f * c for fs, cs in zip(flows, path_costs) for f, c in zip(fs, cs))
        lower = sum(f * c for fs, cs in zip(target, path_costs) for f, c in zip(fs, cs))
        gap = (current - lower) / current if current > 0 else 0.0
        if gap < gap_tol:
            break

        y = _edge_flows(demands, target)
        dx = {e: y.get(e, 0.0) - x.get(e, 0.0) for e in set(x) | set(y)}
        step = _line_search(kind, states, x, dx)
        flows = [[f + step * (t - f) for f, t in zip(fs, ts)] for fs, ts in zip(flows, target)]
        x = _edge_flows(demands, flows)
        history.append(_objective(kind, states, x))

    return AssignmentResult(path_flows=flows, edge_flows=x, iterations=it, relative_gap=gap, history=history)


def all_on_fastest(demands: List[ODDemand]) -> AssignmentResult:
    """The naive plan: every diverted vehicle takes the fastest free-flow detour."""
    flows = [[od.demand_vph if i == 0 else 0.0 for i in range(len(od.detours))] for od in demands]
    return AssignmentResult(flows, _edge_flows(demands, flows), iterations=0, relative_gap=float("nan"))
