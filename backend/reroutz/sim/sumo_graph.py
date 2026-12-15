"""
Convert a SUMO network into the same kind of graph the API uses, so the
optimiser can plan directly on the simulated roads. Every edge keeps its
SUMO id, which is how a plan is turned back into SUMO routes.
"""

from __future__ import annotations

from typing import Dict

import networkx as nx

PASSENGER = "passenger"


def road_class_from_type(edge_type: str) -> str:
    """'highway.primary_link' -> 'primary_link' (what simulated.road_class expects)."""
    if not edge_type:
        return "unclassified"
    return edge_type.split(".", 1)[1] if "." in edge_type else edge_type


def graph_from_net(net) -> nx.MultiDiGraph:
    """`net` is a sumolib network (sumolib.net.readNet)."""
    G = nx.MultiDiGraph()
    node_ids: Dict[str, int] = {}

    def node(n) -> int:
        sid = n.getID()
        if sid not in node_ids:
            node_ids[sid] = len(node_ids)
            x, y = n.getCoord()
            lon, lat = net.convertXY2LonLat(x, y)
            G.add_node(node_ids[sid], x=lon, y=lat, sumo_id=sid)
        return node_ids[sid]

    for e in net.getEdges():
        if e.getFunction() == "internal" or not e.allows(PASSENGER):
            continue
        u, v = node(e.getFromNode()), node(e.getToNode())
        speed_ms = e.getSpeed()
        G.add_edge(
            u, v,
            sumo_id=e.getID(),
            length=float(e.getLength()),
            speed_kph=float(speed_ms) * 3.6,
            travel_time=float(e.getLength()) / max(speed_ms, 0.1),
            lanes=str(e.getLaneNumber()),
            oneway=True,                       # SUMO edges are already one direction
            highway=road_class_from_type(e.getType()),
            name=e.getName() or e.getID(),
        )
    return G


def sumo_id_index(G: nx.MultiDiGraph) -> Dict[str, tuple]:
    """SUMO edge id -> (u, v, key) in the graph."""
    return {d["sumo_id"]: (u, v, k) for u, v, k, d in G.edges(keys=True, data=True)}
