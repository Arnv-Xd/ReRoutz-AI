import datetime as dt

import pytest

from conftest import between, node_id
from reroutz.optimizer.candidates import find_detours, simple_routing_graph
from reroutz.optimizer.capacity import (
    ALPHA, bpr_time, capacity_vph, edge_states, flow_from_speed, lanes_per_direction,
)
from reroutz.traffic.service import TrafficService


@pytest.mark.parametrize("data, lanes", [
    ({"highway": "primary", "lanes": "4"}, 2),                    # two-way: 4 total -> 2 each way
    ({"highway": "primary", "lanes": "3", "oneway": True}, 3),
    ({"highway": "secondary", "lanes": "2;3"}, 1),
    ({"highway": "primary"}, 2),                                  # no tag: default for the class
    ({"highway": "residential"}, 1),
    ({"highway": ["trunk_link"], "lanes": ["2", "3"], "oneway": True}, 2),
])
def test_lanes(data, lanes):
    assert lanes_per_direction(data) == lanes


def test_capacity_scales_with_class_and_lanes():
    assert capacity_vph({"highway": "primary", "lanes": "4"}) == 3000
    assert capacity_vph({"highway": "residential"}) == 400
    assert capacity_vph({"highway": "something_odd"}) == 600


def test_bpr_and_its_inverse():
    t0, cap = 60.0, 1500.0
    assert bpr_time(t0, 0, cap) == t0
    assert bpr_time(t0, cap, cap) == pytest.approx(t0 * (1 + ALPHA))
    for flow in (300, 900, 1500):
        slowdown = bpr_time(t0, flow, cap) / t0          # = free speed / current speed
        assert flow_from_speed(40 / slowdown, 40, cap) == pytest.approx(flow, rel=1e-6)
    assert flow_from_speed(45, 40, cap) == 0.0           # faster than free flow: empty road
    assert flow_from_speed(1, 40, cap) == pytest.approx(cap)   # a crawl means a queue: flow stops at capacity


def test_edge_states_pick_up_peak_traffic(store):
    svc = TrafficService(store)
    edges = list(store.G.edges(keys=True))
    night = edge_states(store, edges, svc, when=dt.datetime(2026, 12, 14, 3))
    peak = edge_states(store, edges, svc, when=dt.datetime(2026, 12, 14, 18))
    assert sum(s.base_flow for s in peak.values()) > sum(s.base_flow for s in night.values())
    e = edges[0]
    assert peak[e].marginal_time() >= peak[e].time_at() >= peak[e].t0


def test_detours_avoid_the_block_and_differ(store):
    states = edge_states(store, store.G.edges(keys=True))
    blocked = store.incident_block(*between((2, 2), (2, 3)))
    D = simple_routing_graph(store.G, states, blocked)
    detours = find_detours(D, states, node_id(2, 2), node_id(2, 3), k=3)

    assert len(detours) == 3
    times = [d.free_flow_time_s for d in detours]
    assert times == sorted(times)
    for d in detours:
        assert not set(d.edges) & blocked
        assert d.nodes[0] == node_id(2, 2) and d.nodes[-1] == node_id(2, 3)
    for i, a in enumerate(detours):
        for b in detours[i + 1:]:
            assert a.overlap(b) <= 0.7


def test_stretch_limit_drops_silly_detours(store):
    states = edge_states(store, store.G.edges(keys=True))
    blocked = store.incident_block(*between((2, 2), (2, 3)))
    D = simple_routing_graph(store.G, states, blocked)
    tight = find_detours(D, states, node_id(2, 2), node_id(2, 3), k=5, max_stretch=1.0)
    # every shortest detour around one block is 3 hops; only equal-length ones survive
    assert tight and all(len(d.edges) == 3 for d in tight)


def test_no_detour_when_cut_off(store):
    states = edge_states(store, store.G.edges(keys=True))
    corner = node_id(0, 0)
    blocked = set(store.G.out_edges(corner, keys=True))
    D = simple_routing_graph(store.G, states, blocked)
    assert find_detours(D, states, corner, node_id(0, 1)) == []
