"""Simulation pieces that don't need SUMO installed."""

import math

import pytest

from conftest import make_grid
from reroutz.graph.store import GraphStore
from reroutz.sim.experiments import mean_ci, pick_incidents, summarise
from reroutz.sim.routes import QuotaAllocator, first_closed_ahead, splice_route
from reroutz.sim.runner import SimTraffic
from reroutz.sim.sumo_graph import graph_from_net, road_class_from_type, sumo_id_index


# a straight road a-b-X-c-d through junctions 0..5 (X is closed), plus detour edges
START = {"a": 0, "b": 1, "X": 2, "c": 3, "d": 4, "p": 2, "q": 9, "r": 1, "s": 8}
END = {"a": 1, "b": 2, "X": 3, "c": 4, "d": 5, "p": 9, "q": 3, "r": 8, "s": 4}


def test_splice_route_replaces_closed_edge():
    route = ["a", "b", "X", "c", "d"]
    # detour p,q runs 2 -> 9 -> 3, exactly around X
    assert splice_route(route, 1, {"X"}, ["p", "q"], START, END) == ["b", "p", "q", "c", "d"]
    assert splice_route(route, 0, {"X"}, ["p", "q"], START, END) == ["a", "b", "p", "q", "c", "d"]


def test_splice_route_with_upstream_split():
    route = ["a", "b", "X", "c", "d"]
    # detour r,s leaves at junction 1 (before b) and rejoins at junction 4 (after c)
    assert splice_route(route, 0, {"X"}, ["r", "s"], START, END) == ["a", "r", "s", "d"]
    # a vehicle already on b has passed junction 1: it can't take this detour
    assert splice_route(route, 1, {"X"}, ["r", "s"], START, END) is None


def test_splice_route_nothing_to_do():
    route = ["a", "b", "X", "c"]
    assert splice_route(route, 2, {"X"}, ["p", "q"], START, END) is None    # already on the closed edge
    assert splice_route(route, 3, {"X"}, ["p", "q"], START, END) is None    # closed edge is behind
    assert splice_route(route, 0, {"Y"}, ["p", "q"], START, END) is None
    assert first_closed_ahead(route, 0, {"X", "c"}) == "X"


def test_quota_allocator_follows_shares():
    alloc = QuotaAllocator([0.5, 0.3, 0.2])
    picks = [alloc.next() for _ in range(100)]
    assert [picks.count(i) for i in range(3)] == [50, 30, 20]
    # small numbers stay close to the plan too
    alloc = QuotaAllocator([0.7, 0.3])
    first = [alloc.next() for _ in range(10)]
    assert first.count(0) == 7


def test_quota_allocator_with_zero_shares():
    alloc = QuotaAllocator([0.0, 0.0])
    assert {alloc.next() for _ in range(4)} == {0, 1}


class FakeNode:
    def __init__(self, sid, x, y):
        self.sid, self.xy = sid, (x, y)

    def getID(self):
        return self.sid

    def getCoord(self):
        return self.xy


class FakeEdge:
    def __init__(self, sid, a, b, length=100.0, speed=13.89, lanes=2, etype="highway.primary",
                 function="", passenger=True, name="Hosur Road"):
        self.__dict__.update(locals())

    def getID(self): return self.sid
    def getFromNode(self): return self.a
    def getToNode(self): return self.b
    def getLength(self): return self.length
    def getSpeed(self): return self.speed
    def getLaneNumber(self): return self.lanes
    def getType(self): return self.etype
    def getFunction(self): return self.function
    def getName(self): return self.name
    def allows(self, vclass): return self.passenger


class FakeNet:
    def __init__(self, edges):
        self.edges = edges

    def getEdges(self):
        return self.edges

    def convertXY2LonLat(self, x, y):
        return 77.6 + x / 100_000, 12.9 + y / 100_000


def test_graph_from_sumo_net():
    a, b, c = FakeNode("A", 0, 0), FakeNode("B", 100, 0), FakeNode("C", 100, 100)
    net = FakeNet([
        FakeEdge("ab", a, b),
        FakeEdge("-ab", b, a),
        FakeEdge("bc", b, c, etype="highway.residential", lanes=1, speed=8.33),
        FakeEdge(":B_0", b, b, function="internal"),
        FakeEdge("rail", a, c, passenger=False),
    ])
    G = graph_from_net(net)
    assert G.number_of_nodes() == 3
    assert G.number_of_edges() == 3
    index = sumo_id_index(G)
    ab = G.edges[index["ab"]]
    assert ab["speed_kph"] == pytest.approx(50.0, rel=1e-3)
    assert ab["highway"] == "primary" and ab["oneway"] is True and ab["lanes"] == "2"
    assert G.nodes[index["ab"][0]]["x"] == pytest.approx(77.6)
    assert road_class_from_type("highway.primary_link") == "primary_link"
    assert road_class_from_type("") == "unclassified"


def test_sim_traffic_readings():
    G = make_grid(3, 3)
    for i, (u, v, k) in enumerate(G.edges(keys=True)):
        G.edges[u, v, k]["sumo_id"] = f"e{i}"
    store = GraphStore(G)
    traffic = SimTraffic(store)
    edge = next(iter(store.G.edges(keys=True)))
    sid = store.G.edges[edge]["sumo_id"]
    assert traffic.edge_reading(edge).congestion == 0.0          # nothing measured: free flow
    traffic.observe(sid, 5.0, 2)                                  # 18 km/h
    traffic.observe(sid, 5.0, 0)                                  # empty steps are ignored
    assert traffic.edge_reading(edge).current_speed_kph == pytest.approx(18.0)


def test_pick_incidents_spread_out():
    G = make_grid(9, 9)
    for u, v, k in G.edges(keys=True):
        G.edges[u, v, k]["highway"] = "primary"
    store = GraphStore(G)
    picks = pick_incidents(store, 4, seed=3, min_gap_m=200)
    assert len(picks) == 4
    for i, p in enumerate(picks):
        for q in picks[i + 1:]:
            assert store.distance_m(*p, *q) >= 200
    assert picks == pick_incidents(store, 4, seed=3, min_gap_m=200)     # reproducible


def test_mean_ci():
    m, ci = mean_ci([10, 12, 14])
    assert m == 12 and ci == pytest.approx(4.968, rel=1e-3)
    m, ci = mean_ci([5])
    assert m == 5 and math.isnan(ci)


def test_summary_table():
    rows = []
    for seed in (1, 2):
        for s, loss in (("none", 90.0), ("naive", 60.0), ("reroutz", 45.0)):
            rows.append({"strategy": s, "seed": seed, "incident_lat": 12.9, "incident_lon": 77.6,
                         "total_time_loss_veh_h": loss + seed, "max_queue_veh": 10, "teleports": 0,
                         "mean_trip_duration_s": 300.0, "reroute_fallbacks": 1, "vehicles_handled": 20})
    text = summarise(rows)
    assert "| reroutz | -15.0 ± 0.0" in text
    assert "2/2" in text
    assert "2 of 40 handled vehicles" in text
