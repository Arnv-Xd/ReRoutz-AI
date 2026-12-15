import datetime as dt

import pytest

from conftest import between, make_grid, node_id
from reroutz.graph.store import GraphStore
from reroutz.optimizer.planner import main_road_chain, plan_diversion, real_turns
from reroutz.traffic.service import TrafficService


def arterial_grid():
    """7x7 grid: row 3 is a four-lane primary road, rows 1 and 5 and columns 0 and 6 are secondary."""
    G = make_grid(7, 7)
    for u, v, k in G.edges(keys=True):
        (r1, c1), (r2, c2) = divmod(u, 100), divmod(v, 100)
        if r1 == r2 == 3:
            G.edges[u, v, k].update(highway="primary", lanes="4", speed_kph=50.0, name="Main Road")
        elif r1 == r2 and r1 in (1, 5) or c1 == c2 and c1 in (0, 6):
            G.edges[u, v, k].update(highway="secondary", lanes="2", speed_kph=40.0, name="Ring Road")
    return GraphStore(G)


def test_straight_on_is_not_a_turn_even_if_the_name_changes():
    store = GraphStore(make_grid(5, 5))
    path = [node_id(2, 0), node_id(2, 1), node_id(2, 2), node_id(2, 3)]
    for a, b in zip(path, path[1:]):
        store.G.edges[a, b, 0]["name"] = "Some Flyover"
    store.G.edges[node_id(2, 2), node_id(2, 3), 0]["name"] = "Some Underpass"
    assert real_turns(store, path) == []


def test_right_angle_at_a_junction_is_a_turn():
    store = GraphStore(make_grid(5, 5))
    path = [node_id(2, 0), node_id(2, 1), node_id(3, 1), node_id(4, 1)]
    store.G.edges[node_id(2, 0), node_id(2, 1), 0]["name"] = "First Road"
    for a, b in zip(path[1:], path[2:]):
        store.G.edges[a, b, 0]["name"] = "Second Road"
    assert real_turns(store, path) == [(node_id(2, 1), "Second Road")]


def test_bends_and_slip_lanes_are_not_turns():
    store = GraphStore(make_grid(5, 5))
    # one road that bends at (2, 1): same name, so no instruction needed
    bend = [node_id(2, 0), node_id(2, 1), node_id(3, 1), node_id(4, 1)]
    for a, b in zip(bend, bend[1:]):
        store.G.edges[a, b, 0]["name"] = "Palace Road"
    assert real_turns(store, bend) == []
    # a short unnamed connector before the new road: the turn is reported once, onto the named road
    path = [node_id(0, 0), node_id(0, 1), node_id(1, 1), node_id(2, 1), node_id(3, 1)]
    store.G.edges[node_id(0, 0), node_id(0, 1), 0]["name"] = "First Road"
    store.G.edges[node_id(0, 1), node_id(1, 1), 0].pop("name", None)
    store.G.edges[node_id(0, 1), node_id(1, 1), 0]["length"] = 40.0
    for a, b in zip(path[2:], path[3:]):
        store.G.edges[a, b, 0]["name"] = "Second Road"
    assert real_turns(store, path) == [(node_id(0, 1), "Second Road")]


def test_rejoining_the_closed_road_is_not_a_turn_post():
    store = GraphStore(make_grid(5, 5))
    path = [node_id(2, 0), node_id(2, 1), node_id(3, 1), node_id(4, 1)]
    store.G.edges[node_id(2, 0), node_id(2, 1), 0]["name"] = "First Road"
    for a, b in zip(path[1:], path[2:]):
        store.G.edges[a, b, 0]["name"] = "Main Road"
    assert real_turns(store, path, skip_onto=["Main Road"]) == []


def test_main_road_chain_keeps_to_the_bigger_road():
    store = arterial_grid()
    chain = main_road_chain(store, node_id(3, 3), upstream=True, max_m=10_000)
    # back along row 3 to the edge of the grid, then onto column 0 (the next biggest road)
    assert [n for n, _ in chain[:3]] == [node_id(3, c) for c in (2, 1, 0)]
    assert chain[3][0] % 100 == 0
    dists = [d for _, d in chain]
    assert dists == sorted(dists)


def test_overflow_is_diverted_upstream():
    store = arterial_grid()
    peak = dt.datetime(2026, 12, 14, 14, 30)
    plan = plan_diversion(store, between((3, 3), (3, 4)), traffic=TrafficService(store), when=peak,
                          radius_m=1500, closure="full")
    assert plan["status"] == "success"
    closed = {tuple(d["closed_edge"]) for d in plan["directions"]}

    for d in plan["directions"]:
        up = d["upstream"]
        assert up is not None
        assert d["diverted_upstream_vph"] > 0
        assert up["distance_before_m"] >= 300
        u, v = d["closed_edge"][:2]
        arriving = [n for n, _ in main_road_chain(store, u, upstream=True, max_m=2000, came_from=v)]
        assert up["split_node"] in arriving                  # the split is on the road traffic arrives by
        for x in up["detours"]:
            assert x["edges"][-1][1] not in arriving         # and the detour rejoins past the block
        assert sum(x["flow_vph"] for x in up["detours"]) == pytest.approx(up["diverted_vph"], abs=1.0)
        for x in up["detours"]:
            assert not closed & {tuple(e) for e in x["edges"]}
        placed = d["diverted_locally_vph"] + d["diverted_upstream_vph"] + d["unplaced_vph"]
        assert placed == pytest.approx(d["to_divert_vph"], abs=0.3)
    assert "earlier" in plan["capacity_note"]


def test_partial_closure_diverts_only_the_excess():
    store = arterial_grid()
    traffic = TrafficService(store)
    peak = dt.datetime(2026, 12, 14, 18, 30)
    full = plan_diversion(store, between((3, 3), (3, 4)), traffic=traffic, when=peak, radius_m=1500)
    part = plan_diversion(store, between((3, 3), (3, 4)), traffic=traffic, when=peak, radius_m=1500,
                          closure="partial")
    for f, p in zip(full["directions"], part["directions"]):
        assert p["passing_vph"] > 0
        assert p["to_divert_vph"] == pytest.approx(f["demand_vph"] - p["passing_vph"], abs=0.2)
        assert p["to_divert_vph"] < f["to_divert_vph"]


def test_a_junction_stub_is_extended_along_its_road():
    """A click on a 15 m piece at a junction blocks a real stretch of that road, not just the stub."""
    G = make_grid(5, 5)
    a, b = node_id(2, 1), node_id(2, 2)
    # split the road at a junction into a 15 m stub and the rest, as OSM does
    G.add_node(9201, y=G.nodes[a]["y"], x=G.nodes[a]["x"] + (G.nodes[b]["x"] - G.nodes[a]["x"]) * 0.14)
    for x, y in ((a, b), (b, a)):
        G.remove_edge(x, y)
    for x, y, length in ((a, 9201, 15.0), (9201, b, 95.0), (b, 9201, 95.0), (9201, a, 15.0)):
        G.add_edge(x, y, length=length, travel_time=length / 8, highway="residential", name="Stub Road")
    store = GraphStore(G)
    lat = G.nodes[a]["y"]
    lon = G.nodes[a]["x"] + (G.nodes[9201]["x"] - G.nodes[a]["x"]) / 2
    stretch = store.incident_stretch(lat, lon)
    assert [e[:2] for e in stretch] in ([(a, 9201), (9201, b)], [(9201, a), (b, 9201)][::-1])
    assert sum(G.edges[e]["length"] for e in stretch) >= 60
    blocked = store.incident_block(lat, lon)
    assert {(a, 9201), (9201, b), (b, 9201), (9201, a)} <= {e[:2] for e in blocked}
