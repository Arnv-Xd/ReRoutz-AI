"""
Patrol routing: visit a set of incidents in a good order.

This is an open travelling-salesman problem (start fixed, no return).
We build a travel-time matrix on the real road graph, take a greedy
nearest-neighbour order and then improve it with 2-opt: keep reversing a
segment of the route while that makes the total time shorter.

Road travel times are not symmetric (one-way streets), so every candidate
move is scored on the full route instead of with the usual two-edge shortcut.
With at most ~25 stops that is still fast.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence, Tuple

import networkx as nx
import numpy as np

from .store import GraphStore

MAX_STOPS = 25


@dataclass
class TravelMatrix:
    times: np.ndarray                    # seconds, inf where unreachable
    dists: np.ndarray                    # metres
    paths: Dict[Tuple[int, int], List[int]]


def build_matrix(store: GraphStore, nodes: Sequence[int]) -> TravelMatrix:
    n = len(nodes)
    times = np.full((n, n), np.inf)
    dists = np.full((n, n), np.inf)
    paths: Dict[Tuple[int, int], List[int]] = {}
    weight = store.weight_fn()

    for i, src in enumerate(nodes):
        lengths, routes = nx.single_source_dijkstra(store.G, src, weight=weight)
        for j, dst in enumerate(nodes):
            if i == j:
                times[i, j] = dists[i, j] = 0.0
                paths[(i, j)] = [src]
            elif dst in lengths:
                times[i, j] = lengths[dst]
                dists[i, j] = store.path_length_m(routes[dst])
                paths[(i, j)] = routes[dst]
    return TravelMatrix(times, dists, paths)


def route_cost(order: Sequence[int], cost: np.ndarray) -> float:
    return float(sum(cost[a, b] for a, b in zip(order, order[1:])))


def nearest_neighbour(cost: np.ndarray, start: int = 0) -> List[int]:
    n = cost.shape[0]
    order = [start]
    left = set(range(n)) - {start}
    while left:
        here = order[-1]
        nxt = min(left, key=lambda j: cost[here, j])
        order.append(nxt)
        left.remove(nxt)
    return order


def two_opt(order: Sequence[int], cost: np.ndarray, max_rounds: int = 50) -> List[int]:
    """Improve an open route that starts at order[0] (the start stays fixed)."""
    best = list(order)
    best_cost = route_cost(best, cost)
    n = len(best)

    for _ in range(max_rounds):
        improved = False
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                c = route_cost(candidate, cost)
                if c < best_cost - 1e-9:
                    best, best_cost = candidate, c
                    improved = True
        if not improved:
            break
    return best


def plan_patrol(store: GraphStore, points: Sequence[Tuple[float, float]]) -> Dict:
    """Order `points` (lat, lon) starting from points[0]."""
    n = len(points)
    if n == 0:
        return {"status": "error", "message": "No points given."}
    if n > MAX_STOPS:
        return {"status": "error", "message": f"Too many stops ({n}), the limit is {MAX_STOPS}."}

    nodes = [store.nearest_node(lat, lon) for lat, lon in points]
    if n == 1:
        return {
            "status": "success",
            "order": [0],
            "route_coordinates": store.path_coords(nodes),
            "total_travel_time_s": 0.0,
            "total_distance_m": 0.0,
            "greedy_travel_time_s": 0.0,
        }

    m = build_matrix(store, nodes)
    greedy = nearest_neighbour(m.times)
    if not np.isfinite(route_cost(greedy, m.times)):
        return {"status": "error", "message": "Some stops cannot be reached by road from the others."}
    order = two_opt(greedy, m.times)

    coords: List[List[float]] = []
    for a, b in zip(order, order[1:]):
        leg = store.path_coords(m.paths[(a, b)])
        coords.extend(leg if not coords else leg[1:])

    return {
        "status": "success",
        "order": order,
        "route_coordinates": coords,
        "total_travel_time_s": round(route_cost(order, m.times), 1),
        "total_distance_m": round(route_cost(order, m.dists), 1),
        "greedy_travel_time_s": round(route_cost(greedy, m.times), 1),
    }
