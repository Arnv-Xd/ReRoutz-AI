"""
Read-only access to the city road graph.

The OSM graph is loaded once and never modified afterwards. Requests that
need to "close" roads pass a set of blocked edges instead, and routing uses a
weight function that skips them. This keeps every request independent, so
concurrent requests can't corrupt each other and we never copy the full
~134k node graph per request.
"""

from __future__ import annotations

import math
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import networkx as nx
import numpy as np
from scipy.spatial import cKDTree

EdgeKey = Tuple[int, int, int]  # (u, v, key) in a MultiDiGraph

# metres per degree, good enough at Bengaluru's latitude for nearest lookups
_M_PER_DEG_LAT = 110_574.0

# an incident blocks at least this much of its road. OSM cuts roads into pieces at
# every junction, and a click on a junction often lands on a 10-20 m stub; closing
# only that stub gives "detours" that U-turn around a gap nobody would notice.
MIN_BLOCK_M = 60.0
# a continuation that turns more than this is a different road, not the same one
MAX_CONTINUE_DEG = 60.0
# OSM often maps one road as two side-by-side ways in the same direction (a main
# carriageway and a side one). A way of the same road this close and this parallel
# to the blocked stretch is part of the same road and is blocked with it.
PARALLEL_WITHIN_M = 30.0
PARALLEL_DEG = 30.0

# higher = more important road; used to prefer the main road at a big junction
ROAD_RANK = {
    "motorway": 7, "trunk": 6, "primary": 5, "secondary": 4, "tertiary": 3,
    "unclassified": 2, "residential": 1, "living_street": 0, "service": 0,
}


def _road_id(edge_data: dict) -> str:
    """What makes two edges "the same road": the name, or the class when unnamed."""
    name = edge_data.get("name")
    if isinstance(name, list):
        name = name[0] if name else None
    if name:
        return f"name:{name}"
    hw = edge_data.get("highway", "")
    if isinstance(hw, list):
        hw = hw[0] if hw else ""
    return f"class:{str(hw).replace('_link', '')}"


def _rank(edge_data: dict) -> int:
    hw = edge_data.get("highway", "")
    if isinstance(hw, list):
        hw = hw[0] if hw else ""
    return ROAD_RANK.get(str(hw).replace("_link", ""), 1)


class GraphStore:
    def __init__(self, graph: nx.MultiDiGraph):
        if graph.number_of_nodes() == 0:
            raise ValueError("graph has no nodes")
        self.G = graph
        nx.freeze(self.G)

        self._node_ids = np.array(list(self.G.nodes), dtype=np.int64)
        lats = np.array([self.G.nodes[n]["y"] for n in self._node_ids])
        lons = np.array([self.G.nodes[n]["x"] for n in self._node_ids])
        self._lat0 = float(lats.mean())
        self._m_per_deg_lon = _M_PER_DEG_LAT * math.cos(math.radians(self._lat0))
        self._tree = cKDTree(np.column_stack(self._project(lats, lons)))

    # ------------------------------------------------------------------ loading
    @classmethod
    def from_osm(cls, lat: float, lon: float, dist_m: int) -> "GraphStore":
        import osmnx as ox

        G = ox.graph_from_point((lat, lon), dist=dist_m, network_type="drive")
        G = ox.add_edge_speeds(G)
        G = ox.add_edge_travel_times(G)
        return cls(G)

    # ------------------------------------------------------------ geometry
    def _project(self, lats, lons):
        x = np.asarray(lons) * self._m_per_deg_lon
        y = np.asarray(lats) * _M_PER_DEG_LAT
        return x, y

    def node_latlon(self, node: int) -> Tuple[float, float]:
        data = self.G.nodes[node]
        return data["y"], data["x"]

    def distance_m(self, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        dx = (lon2 - lon1) * self._m_per_deg_lon
        dy = (lat2 - lat1) * _M_PER_DEG_LAT
        return math.hypot(dx, dy)

    def nearest_node(self, lat: float, lon: float) -> int:
        x, y = self._project(lat, lon)
        _, idx = self._tree.query([float(x), float(y)])
        return int(self._node_ids[idx])

    def nodes_within(self, lat: float, lon: float, radius_m: float) -> List[int]:
        x, y = self._project(lat, lon)
        idx = self._tree.query_ball_point([float(x), float(y)], r=radius_m)
        return [int(self._node_ids[i]) for i in idx]

    def _edges_near(self, lat: float, lon: float, search_nodes: int = 8):
        """(distance_m, edge) for edges around the k nearest nodes."""
        x, y = self._project(lat, lon)
        k = min(search_nodes, len(self._node_ids))
        _, idxs = self._tree.query([float(x), float(y)], k=k)
        idxs = np.atleast_1d(idxs)

        px, py = float(x), float(y)
        found = {}
        for i in idxs:
            n = int(self._node_ids[i])
            for u, v, key in list(self.G.out_edges(n, keys=True)) + list(self.G.in_edges(n, keys=True)):
                if (u, v, key) not in found:
                    found[(u, v, key)] = self._point_segment_m(px, py, u, v)
        if not found:
            raise ValueError("no edges near point")
        return sorted((d, e) for e, d in found.items())

    def nearest_edge(self, lat: float, lon: float, search_nodes: int = 8) -> EdgeKey:
        """Closest edge to a point, checking edges around the k nearest nodes."""
        return self._edges_near(lat, lon, search_nodes)[0][1]

    def incident_edge(self, lat: float, lon: float, snap_m: float = 25.0) -> EdgeKey:
        """The road an incident is on.

        Like nearest_edge, but at a big junction a reported point is often a
        few metres closer to a service lane or slip road than to the main road
        it is really about. Among roads within `snap_m` of the closest one, the
        most important road class wins.
        """
        near = self._edges_near(lat, lon, search_nodes=12)
        limit = near[0][0] + snap_m
        candidates = [(d, e) for d, e in near if d <= limit]
        return max(candidates, key=lambda de: (_rank(self.G.edges[de[1]]), -de[0]))[1]

    def _point_segment_m(self, px: float, py: float, u: int, v: int) -> float:
        (ulat, ulon), (vlat, vlon) = self.node_latlon(u), self.node_latlon(v)
        ax, ay = self._project(ulat, ulon)
        bx, by = self._project(vlat, vlon)
        ax, ay, bx, by = float(ax), float(ay), float(bx), float(by)
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
        return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

    # ------------------------------------------------------------ blocking
    def edges_between(self, u: int, v: int) -> List[EdgeKey]:
        data = self.G.get_edge_data(u, v) or {}
        return [(u, v, k) for k in data]

    def _bearing(self, a: int, b: int) -> float:
        (lat1, lon1), (lat2, lon2) = self.node_latlon(a), self.node_latlon(b)
        dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
        return math.degrees(math.atan2(dx, lat2 - lat1)) % 360

    def _turn(self, a: int, b: int, c: int) -> float:
        change = abs(self._bearing(a, b) - self._bearing(b, c)) % 360
        return min(change, 360 - change)

    def incident_stretch(self, lat: float, lon: float, min_m: float = MIN_BLOCK_M) -> List[EdgeKey]:
        """The stretch of road an incident blocks, in driving order.

        Starts from incident_edge and, while it is shorter than `min_m`, grows
        along the same road (same name, or same class when unnamed) at both
        ends, never doubling back or turning sharply onto a crossing street.
        """
        first = self.incident_edge(lat, lon)
        chain = [first]
        nodes = {first[0], first[1]}
        road = _road_id(self.G.edges[first])
        length = float(self.G.edges[first].get("length", 0.0))
        grew = True
        while length < min_m and grew:
            grew = False
            # forward from the last node
            a, b, _ = chain[-1]
            ahead = [(b, c, k) for _, c, k, d in self.G.out_edges(b, keys=True, data=True)
                     if c not in nodes and _road_id(d) == road and self._turn(a, b, c) <= MAX_CONTINUE_DEG]
            if ahead:
                e = min(ahead, key=lambda e: self._turn(a, b, e[1]))
                chain.append(e)
                nodes.add(e[1])
                length += float(self.G.edges[e].get("length", 0.0))
                grew = True
            if length >= min_m:
                break
            # backward from the first node
            b, c, _ = chain[0]
            behind = [(p, b, k) for p, _, k, d in self.G.in_edges(b, keys=True, data=True)
                      if p not in nodes and _road_id(d) == road and self._turn(p, b, c) <= MAX_CONTINUE_DEG]
            if behind:
                e = min(behind, key=lambda e: self._turn(e[0], b, c))
                chain.insert(0, e)
                nodes.add(e[0])
                length += float(self.G.edges[e].get("length", 0.0))
                grew = True
        return chain

    def _beside(self, lat: float, lon: float, a: int, b: int) -> Optional[float]:
        """Sideways distance (m) from a point to segment a-b, or None if the point
        lies before a or past b rather than beside the segment."""
        px, py = (float(c) for c in self._project(lat, lon))
        (alat, alon), (blat, blon) = self.node_latlon(a), self.node_latlon(b)
        ax, ay = (float(c) for c in self._project(alat, alon))
        bx, by = (float(c) for c in self._project(blat, blon))
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        if seg2 == 0:
            return None
        t = ((px - ax) * dx + (py - ay) * dy) / seg2
        if not 0.0 < t < 1.0:
            return None
        return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

    def parallel_ways(self, stretch: List[EdgeKey]) -> List[EdgeKey]:
        """Edges of the same road running alongside the stretch in the same direction.

        "Alongside" means the edge's middle sits beside the stretch, within
        PARALLEL_WITHIN_M, not before or after it: the pieces of road that
        continue the stretch are not blocked.
        """
        road = _road_id(self.G.edges[stretch[0]])
        inside = {n for e in stretch for n in e[:2]}
        found: Dict[EdgeKey, None] = {}
        for u, v, _ in stretch:
            heading = self._bearing(u, v)
            (ulat, ulon), (vlat, vlon) = self.node_latlon(u), self.node_latlon(v)
            for _, e in self._edges_near((ulat + vlat) / 2, (ulon + vlon) / 2, search_nodes=16):
                if e in found or (e[0] in inside and e[1] in inside) or e[0] == e[1]:
                    continue
                if _road_id(self.G.edges[e]) != road:
                    continue
                turn = abs(heading - self._bearing(e[0], e[1])) % 360
                if min(turn, 360 - turn) > PARALLEL_DEG:
                    continue
                (alat, alon), (blat, blon) = self.node_latlon(e[0]), self.node_latlon(e[1])
                mid = ((alat + blat) / 2, (alon + blon) / 2)
                gaps = [self._beside(*mid, a, b) for a, b, _ in stretch]
                if any(g is not None and g <= PARALLEL_WITHIN_M for g in gaps):
                    found[e] = None
        return list(found)

    def incident_block(self, lat: float, lon: float, whole_junction: bool = False) -> Set[EdgeKey]:
        """Edges closed by an incident at (lat, lon).

        By default the incident's stretch of road (incident_stretch) is closed
        in both directions. With whole_junction=True every edge touching the
        nearest node is closed too (useful for incidents sitting on an
        intersection).
        """
        stretch = self.incident_stretch(lat, lon)
        blocked: Set[EdgeKey] = set()
        for u, v, _ in stretch + self.parallel_ways(stretch):
            blocked |= set(self.edges_between(u, v)) | set(self.edges_between(v, u))
        if whole_junction:
            node = self.nearest_node(lat, lon)
            blocked |= set(self.G.out_edges(node, keys=True))
            blocked |= set(self.G.in_edges(node, keys=True))
        return blocked

    def block_points(self, points: Iterable[Tuple[float, float]], whole_junction: bool = False) -> Set[EdgeKey]:
        blocked: Set[EdgeKey] = set()
        for lat, lon in points:
            blocked |= self.incident_block(lat, lon, whole_junction=whole_junction)
        return blocked

    # ------------------------------------------------------------ routing
    def weight_fn(
        self,
        blocked: Optional[Set[EdgeKey]] = None,
        attr: str = "travel_time",
        overrides: Optional[Dict[EdgeKey, float]] = None,
    ) -> Callable:
        """Weight function for networkx that skips blocked edges.

        For a multigraph networkx passes all parallel edges as {key: data};
        we return the cheapest open one, or None to hide the connection.
        `overrides` lets callers replace the cost of specific edges (live
        traffic, congestion from the optimiser) without touching the graph.
        """
        blocked = blocked or set()
        overrides = overrides or {}

        def weight(u, v, parallel):
            best = None
            for key, data in parallel.items():
                if (u, v, key) in blocked:
                    continue
                cost = overrides.get((u, v, key))
                if cost is None:
                    cost = data.get(attr, data.get("length", 1.0))
                if best is None or cost < best:
                    best = cost
            return best

        return weight

    def shortest_path(
        self,
        source: int,
        target: int,
        blocked: Optional[Set[EdgeKey]] = None,
        graph: Optional[nx.MultiDiGraph] = None,
        overrides: Optional[Dict[EdgeKey, float]] = None,
    ) -> Tuple[List[int], float]:
        G = self.G if graph is None else graph
        w = self.weight_fn(blocked, overrides=overrides)
        cost, path = nx.single_source_dijkstra(G, source, target, weight=w)
        return path, float(cost)

    def local_subgraph(self, lat: float, lon: float, radius_m: Optional[float] = None) -> nx.MultiDiGraph:
        """A read-only view of the roads within radius_m of a point."""
        from reroutz.config import settings

        radius = radius_m if radius_m is not None else settings.local_radius_m
        return self.G.subgraph(self.nodes_within(lat, lon, radius))

    def edges_within(self, lat: float, lon: float, radius_m: float) -> List[EdgeKey]:
        """Edges with both ends within radius_m of a point.

        Same edges as local_subgraph(...).edges(keys=True), several times
        faster on the city graph because it skips the subgraph view's filters.
        """
        inside = set(self.nodes_within(lat, lon, radius_m))
        adj = self.G.adj
        return [(u, v, k) for u in inside for v, keyed in adj[u].items() if v in inside for k in keyed]

    # ------------------------------------------------------------ path helpers
    def path_coords(self, path: Sequence[int]) -> List[List[float]]:
        return [[self.G.nodes[n]["y"], self.G.nodes[n]["x"]] for n in path]

    def cheapest_edge(self, u: int, v: int, attr: str = "length") -> Tuple[int, dict]:
        data = self.G.get_edge_data(u, v)
        key = min(data, key=lambda k: data[k].get(attr, float("inf")))
        return key, data[key]

    def path_length_m(self, path: Sequence[int]) -> float:
        return float(sum(self.cheapest_edge(a, b)[1].get("length", 0.0) for a, b in zip(path, path[1:])))

    def road_name(self, u: int, v: int, default: str = "Unnamed road") -> str:
        name = self.cheapest_edge(u, v)[1].get("name", default)
        if isinstance(name, list):
            name = name[0] if name else default
        return str(name)
