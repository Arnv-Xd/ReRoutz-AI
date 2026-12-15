"""
Shortest-path diversion: the original ReRoutz behaviour.

Every road approaching a blocked segment gets the single fastest detour,
ignoring how much traffic the detour can take. It is kept as the baseline
the capacity-aware optimiser is compared against.
"""

from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

import networkx as nx

from .store import GraphStore

LatLon = Tuple[float, float]

MAX_RECOVERY_DEPTH = 5


def _layers_from(G: nx.MultiDiGraph, start: int, max_depth: int) -> List[List[int]]:
    """Nodes grouped by hop distance from start (ignoring direction)."""
    undirected = G.to_undirected(as_view=True)
    layers: List[List[int]] = [[] for _ in range(max_depth + 1)]
    for node, depth in nx.single_source_shortest_path_length(undirected, start, cutoff=max_depth).items():
        layers[depth].append(node)
    return layers


def cluster_diversions(store: GraphStore, target: LatLon, active_cluster: Sequence[LatLon]) -> List[Dict]:
    """Detour for every road feeding the incident at `target`.

    All incidents in `active_cluster` are treated as closed. Traffic is sent
    to the node just past the blockage; if that node is unreachable we try
    nodes further out, up to MAX_RECOVERY_DEPTH hops.
    """
    blocked = store.block_points(active_cluster) | store.incident_block(*target)
    u_target, v_target, _ = store.nearest_edge(*target)
    local = store.local_subgraph(*target)
    if u_target not in local or v_target not in local:
        local = store.G

    weight = store.weight_fn(blocked)
    layers = _layers_from(local, v_target, MAX_RECOVERY_DEPTH)
    manifest = []

    for source, _, data in store.G.in_edges(u_target, data=True):
        if source == v_target:
            continue
        road = data.get("name", "Local street")
        road = road[0] if isinstance(road, list) else road

        if source not in local:
            manifest.append({"from_road": road, "status": "gridlock"})
            continue

        dist, paths = nx.single_source_dijkstra(local, source, weight=weight)
        best = None
        for layer in layers:
            reachable = [n for n in layer if n in dist and n != source]
            if reachable:
                best = min(reachable, key=dist.get)
                break

        if best is None:
            manifest.append({"from_road": road, "status": "gridlock"})
        else:
            manifest.append({
                "from_road": road,
                "coordinates": store.path_coords(paths[best]),
                "travel_time_s": round(dist[best], 1),
                "status": "success",
            })
    return manifest


def route_avoiding(store: GraphStore, start: LatLon, end: LatLon, blocking: Sequence[LatLon]) -> Dict:
    """Fastest A->B route with every blocking incident closed."""
    blocked = store.block_points(blocking)
    try:
        s = store.nearest_node(*start)
        t = store.nearest_node(*end)
    except Exception as exc:
        return {"status": "error", "message": f"Could not snap points to road network: {exc}"}

    try:
        path, cost = store.shortest_path(s, t, blocked=blocked)
    except nx.NetworkXNoPath:
        return {
            "status": "gridlock",
            "message": "No path exists between these points avoiding active blockages.",
            "severed_edges": len(blocked),
        }
    return {
        "status": "success",
        "coordinates": store.path_coords(path),
        "travel_time_s": round(cost, 1),
        "distance_m": round(store.path_length_m(path), 1),
        "severed_edges": len(blocked),
    }
