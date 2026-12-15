"""
Candidate detours around a closed road.

We want a few genuinely different routes, not the shortest path plus nine
copies of it with one extra turn. Yen's algorithm (networkx
shortest_simple_paths) lists loop-free paths in order of cost; we keep a
path only if it doesn't overlap too much with the ones already picked.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import Dict, List, Set

import networkx as nx

from reroutz.graph.store import EdgeKey

from .capacity import EdgeState


@dataclass
class Detour:
    nodes: List[int]
    edges: List[EdgeKey]
    edge_lengths: Dict[EdgeKey, float]
    free_flow_time_s: float

    @property
    def length_m(self) -> float:
        return sum(self.edge_lengths.values())

    def overlap(self, other: "Detour") -> float:
        """Share of the shorter detour's length that the two have in common."""
        shared = self.edge_lengths.keys() & other.edge_lengths.keys()
        if not shared:
            return 0.0
        shared_len = sum(self.edge_lengths[e] for e in shared)
        return shared_len / max(1e-9, min(self.length_m, other.length_m))


def simple_routing_graph(graph, states: Dict[EdgeKey, EdgeState], blocked: Set[EdgeKey]) -> nx.DiGraph:
    """Collapse parallel edges to the cheapest open one and drop closed edges.

    `graph` is a MultiDiGraph or just a list of its (u, v, key) edges.
    """
    D = nx.DiGraph()
    edges = graph.edges(keys=True) if isinstance(graph, nx.Graph) else graph
    for u, v, k in edges:
        e = (u, v, k)
        if e in blocked or e not in states:
            continue
        cost = states[e].time_at()
        if D.has_edge(u, v) and D[u][v]["cost"] <= cost:
            continue
        D.add_edge(u, v, cost=cost, key=k)
    return D


def find_detours(
    D: nx.DiGraph,
    states: Dict[EdgeKey, EdgeState],
    source: int,
    target: int,
    k: int = 3,
    max_overlap: float = 0.7,
    max_examined: int = 40,
    max_stretch: float = 3.0,
) -> List[Detour]:
    """Up to k diverse detours from source to target, best first.

    max_stretch drops routes more than that many times slower than the best
    one; nobody follows a 15-minute detour around a 2-minute block.
    """
    if source not in D or target not in D:
        return []
    chosen: List[Detour] = []
    try:
        for nodes in islice(nx.shortest_simple_paths(D, source, target, weight="cost"), max_examined):
            edges = [(a, b, D[a][b]["key"]) for a, b in zip(nodes, nodes[1:])]
            d = Detour(
                nodes=list(nodes),
                edges=edges,
                edge_lengths={e: states[e].length_m for e in edges},
                free_flow_time_s=sum(states[e].t0 for e in edges),
            )
            if chosen and d.free_flow_time_s > max_stretch * chosen[0].free_flow_time_s:
                break
            if all(d.overlap(c) <= max_overlap for c in chosen):
                chosen.append(d)
            if len(chosen) == k:
                break
    except nx.NetworkXNoPath:
        return []
    return chosen


def penalty_detours(
    D: nx.DiGraph,
    states: Dict[EdgeKey, EdgeState],
    source: int,
    target: int,
    k: int = 3,
    penalty: float = 1.6,
    max_overlap: float = 0.7,
    max_stretch: float = 3.0,
) -> List[Detour]:
    """Like find_detours, but by the penalty method.

    Find the fastest route, make its roads `penalty` times more expensive,
    search again, and repeat. Each round is one Dijkstra, so this stays fast
    over the several-kilometre graphs of the upstream stage, where Yen's
    algorithm needs thousands of searches.
    """
    if source not in D or target not in D:
        return []
    extra: Dict[tuple, float] = {}

    def cost(u, v, data):
        return data["cost"] * extra.get((u, v), 1.0)

    chosen: List[Detour] = []
    for _ in range(3 * k):
        try:
            _, nodes = nx.bidirectional_dijkstra(D, source, target, weight=cost)
        except nx.NetworkXNoPath:
            break
        pairs = list(zip(nodes, nodes[1:]))
        for p in pairs:
            extra[p] = extra.get(p, 1.0) * penalty
        edges = [(a, b, D[a][b]["key"]) for a, b in pairs]
        d = Detour(
            nodes=list(nodes),
            edges=edges,
            edge_lengths={e: states[e].length_m for e in edges},
            free_flow_time_s=sum(states[e].t0 for e in edges),
        )
        if chosen and d.free_flow_time_s > max_stretch * chosen[0].free_flow_time_s:
            break
        if all(d.overlap(c) <= max_overlap for c in chosen):
            chosen.append(d)
        if len(chosen) == k:
            break
    return chosen
