from concurrent.futures import ThreadPoolExecutor

import networkx as nx
import pytest

from conftest import between, latlon, node_id
from reroutz.graph.naive_diversion import cluster_diversions, route_avoiding


def test_nearest_node(store):
    lat, lon = latlon(2, 3)
    assert store.nearest_node(lat + 0.0001, lon - 0.0001) == node_id(2, 3)


def test_nearest_edge_is_the_segment_under_the_point(store):
    u, v, _ = store.nearest_edge(*between((1, 1), (1, 2)))
    assert {u, v} == {node_id(1, 1), node_id(1, 2)}


def test_incident_blocks_both_directions(store):
    blocked = store.incident_block(*between((1, 1), (1, 2)))
    pairs = {(u, v) for u, v, _ in blocked}
    assert pairs == {(node_id(1, 1), node_id(1, 2)), (node_id(1, 2), node_id(1, 1))}


def test_shortest_path_avoids_blocked_edge(store):
    a, b = node_id(0, 0), node_id(0, 4)
    straight, cost = store.shortest_path(a, b)
    assert straight == [node_id(0, c) for c in range(5)]

    blocked = store.incident_block(*between((0, 2), (0, 3)))
    detour, detour_cost = store.shortest_path(a, b, blocked=blocked)
    assert detour_cost > cost
    for x, y in zip(detour, detour[1:]):
        assert {x, y} != {node_id(0, 2), node_id(0, 3)}


def test_graph_is_never_modified(store):
    edges_before = store.G.number_of_edges()
    incident = between((2, 2), (2, 3))
    route_avoiding(store, latlon(0, 0), latlon(4, 4), [incident])
    cluster_diversions(store, incident, [])
    assert store.G.number_of_edges() == edges_before
    with pytest.raises(nx.NetworkXError):
        store.G.remove_node(node_id(0, 0))


def test_local_subgraph_radius(store):
    lat, lon = latlon(2, 2)
    sub = store.local_subgraph(lat, lon, radius_m=120)
    # centre plus its four neighbours (~110 m away), diagonals are ~156 m
    assert set(sub.nodes) == {node_id(2, 2), node_id(1, 2), node_id(3, 2), node_id(2, 1), node_id(2, 3)}


def test_cluster_diversion_finds_detours(store):
    target = between((2, 2), (2, 3))
    manifest = cluster_diversions(store, target, [])
    assert manifest
    assert all(m["status"] == "success" for m in manifest)
    for m in manifest:
        assert len(m["coordinates"]) >= 2


def test_route_gridlock_when_fully_cut_off(store):
    # close both roads leaving the corner junction (0,0)
    corner = [between((0, 0), (0, 1)), between((0, 0), (1, 0))]
    result = route_avoiding(store, latlon(0, 0), latlon(4, 4), corner)
    assert result["status"] == "gridlock"


def test_concurrent_requests_do_not_interfere(store):
    blocked_point = between((0, 2), (0, 3))

    def blocked_call():
        return route_avoiding(store, latlon(0, 0), latlon(0, 4), [blocked_point])["travel_time_s"]

    def open_call():
        return route_avoiding(store, latlon(0, 0), latlon(0, 4), [])["travel_time_s"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(blocked_call if i % 2 else open_call) for i in range(80)]
        results = [f.result() for f in futures]

    open_times = set(results[0::2])
    blocked_times = set(results[1::2])
    assert len(open_times) == 1 and len(blocked_times) == 1
    assert blocked_times.pop() > open_times.pop()
