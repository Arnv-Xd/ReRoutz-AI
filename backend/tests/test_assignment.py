import pytest

from conftest import between
from reroutz.optimizer.assignment import ODDemand, added_vehicle_hours, all_on_fastest, assign
from reroutz.optimizer.candidates import Detour
from reroutz.optimizer.capacity import EdgeState
from reroutz.optimizer.planner import plan_diversion


def two_routes(t0_a=60.0, cap_a=600.0, t0_b=90.0, cap_b=1800.0, base_a=0.0, base_b=0.0, demand=1200.0):
    """One origin, one destination, two separate one-edge routes."""
    ea, eb = (1, 2, 0), (1, 2, 1)
    states = {
        ea: EdgeState(ea, 500.0, t0_a, cap_a, base_a),
        eb: EdgeState(eb, 800.0, t0_b, cap_b, base_b),
    }
    routes = [
        Detour([1, 2], [ea], {ea: 500.0}, t0_a),
        Detour([1, 2], [eb], {eb: 800.0}, t0_b),
    ]
    return states, [ODDemand(1, 2, demand, routes)]


def path_cost(states, detour, extra, marginal):
    st = states[detour.edges[0]]
    x = extra.get(detour.edges[0], 0.0)
    return st.marginal_time(x) if marginal else st.time_at(x)


def test_user_equilibrium_equalises_travel_times():
    states, demands = two_routes()
    res = assign(demands, states, kind="user", gap_tol=1e-7)
    fa, fb = res.path_flows[0]
    assert fa > 0 and fb > 0
    ta = path_cost(states, demands[0].detours[0], res.edge_flows, marginal=False)
    tb = path_cost(states, demands[0].detours[1], res.edge_flows, marginal=False)
    assert ta == pytest.approx(tb, rel=1e-3)
    assert fa + fb == pytest.approx(1200.0)


def test_system_optimum_equalises_marginal_costs():
    states, demands = two_routes()
    res = assign(demands, states, kind="system", gap_tol=1e-7)
    ma = path_cost(states, demands[0].detours[0], res.edge_flows, marginal=True)
    mb = path_cost(states, demands[0].detours[1], res.edge_flows, marginal=True)
    assert ma == pytest.approx(mb, rel=1e-3)


def test_system_optimum_beats_selfish_and_naive():
    states, demands = two_routes()
    so = assign(demands, states, kind="system")
    ue = assign(demands, states, kind="user")
    naive = all_on_fastest(demands)
    so_h = added_vehicle_hours(states, so.edge_flows)
    ue_h = added_vehicle_hours(states, ue.edge_flows)
    naive_h = added_vehicle_hours(states, naive.edge_flows)
    assert so_h <= ue_h + 1e-9 <= naive_h + 1e-9
    # the optimum sends more traffic to the big road than selfish drivers would
    assert so.path_flows[0][1] > ue.path_flows[0][1]


def test_existing_traffic_pushes_flow_away():
    quiet_states, quiet = two_routes()
    busy_states, busy = two_routes(base_b=1700.0)    # the big road is already nearly full
    share_quiet = assign(quiet, quiet_states).shares(0)[1]
    share_busy = assign(busy, busy_states).shares(0)[1]
    assert share_busy < share_quiet


def test_symmetric_routes_split_evenly():
    states, demands = two_routes(t0_a=60, cap_a=900, t0_b=60, cap_b=900, demand=1500)
    shares = assign(demands, states).shares(0)
    assert shares[0] == pytest.approx(0.5, abs=0.01)


def test_converges_and_objective_never_goes_up():
    states, demands = two_routes(demand=2000)
    res = assign(demands, states, kind="system", gap_tol=1e-6)
    assert res.relative_gap < 1e-6
    assert all(b <= a + 1e-9 for a, b in zip(res.history, res.history[1:]))


def test_plan_on_grid(store):
    plan = plan_diversion(store, between((2, 2), (2, 3)), k=3, radius_m=1000)
    assert plan["status"] == "success"
    assert len(plan["directions"]) == 2                    # both directions of the road
    for direction in plan["directions"]:
        shares = [d["share"] for d in direction["detours"]]
        assert sum(shares) == pytest.approx(1.0, abs=1e-3)
        assert len([s for s in shares if s > 0.05]) >= 2   # really split, not all on one road
    cmp = plan["comparison"]
    assert cmp["reroutz"]["added_vehicle_hours"] <= cmp["naive_shortest_path"]["added_vehicle_hours"]
    assert cmp["vehicle_hours_saved_vs_naive"] >= 0


def test_plan_gridlock(store):
    # corner junction (0,0) with both of its roads closed: nothing can get in or out
    plan = plan_diversion(store, between((0, 0), (0, 1)), other_incidents=[between((0, 0), (1, 0))], radius_m=1000)
    assert plan["status"] == "gridlock"


def test_one_way_service_road_is_diverted_upstream():
    """A one-way service road whose start junction has no other exit (like the
    ones beside Bengaluru flyovers): traffic must be turned away a junction earlier."""
    from conftest import LAT0, LON0, STEP, make_grid, node_id
    from reroutz.graph.store import GraphStore

    G = make_grid()
    s1, s2 = 9001, 9002                      # service road just south of row 0
    G.add_node(s1, y=LAT0 - STEP / 2, x=LON0 + 1.5 * STEP)
    G.add_node(s2, y=LAT0 - STEP / 2, x=LON0 + 2.5 * STEP)
    one_way = dict(length=110.0, travel_time=11.0, speed_kph=36.0, lanes="1",
                   highway="service", oneway=True, name="Service Road")
    G.add_edge(node_id(0, 1), s1, **one_way)
    G.add_edge(s1, s2, **one_way)
    G.add_edge(s2, node_id(0, 3), **one_way)
    store = GraphStore(G)

    incident = (LAT0 - STEP / 2, LON0 + 2.0 * STEP)   # middle of s1 -> s2
    plan = plan_diversion(store, incident, radius_m=1000)
    assert plan["status"] == "success"
    assert len(plan["directions"]) == 1               # one-way: only one direction is closed
    detours = plan["directions"][0]["detours"]
    assert detours and detours[0]["split_node"] == node_id(0, 1)   # turned away before the service road
    for d in detours:
        assert [s1, s2, 0] not in d["edges"]


def test_incident_snaps_to_the_main_road_at_a_junction():
    from conftest import LAT0, LON0, STEP, make_grid, node_id
    from reroutz.graph.store import GraphStore

    G = make_grid()
    for u, v in ((node_id(1, 1), node_id(1, 2)), (node_id(1, 2), node_id(1, 1))):
        G.edges[u, v, 0]["highway"] = "primary"
    # a service lane running right next to the main road, a few metres closer to the reported point
    G.add_node(9101, y=LAT0 + STEP + 0.00005, x=LON0 + STEP)
    G.add_node(9102, y=LAT0 + STEP + 0.00005, x=LON0 + 2 * STEP)
    G.add_edge(9101, 9102, length=110.0, travel_time=20.0, highway="service")
    store = GraphStore(G)

    point = (LAT0 + STEP + 0.00004, LON0 + 1.5 * STEP)
    assert set(store.nearest_edge(*point)[:2]) == {9101, 9102}
    assert set(store.incident_edge(*point)[:2]) == {node_id(1, 1), node_id(1, 2)}


def test_detours_only_take_their_spare_capacity():
    """A busy road closed at peak: side streets can't take all of it, the rest is reported."""
    import datetime as dt
    from conftest import make_grid
    from reroutz.graph.store import GraphStore
    from reroutz.traffic.service import TrafficService

    G = make_grid(7, 7)
    for u, v, k in G.edges(keys=True):
        if G.nodes[u]["y"] == G.nodes[v]["y"] == G.nodes[303]["y"]:      # row 3 is a big road
            G.edges[u, v, k].update(highway="primary", lanes="4", speed_kph=50.0)
    store = GraphStore(G)
    peak = dt.datetime(2026, 12, 14, 18, 30)
    plan = plan_diversion(store, between((3, 3), (3, 4)), traffic=TrafficService(store), when=peak, radius_m=1500)

    assert plan["status"] == "success"
    for d in plan["directions"]:
        placed = d["diverted_locally_vph"] + d["diverted_upstream_vph"] + d["unplaced_vph"]
        assert placed == pytest.approx(d["to_divert_vph"], abs=0.3)
        assert d["to_divert_vph"] == pytest.approx(d["demand_vph"])   # full closure: everything leaves
        assert d["diverted_locally_vph"] < d["demand_vph"]  # residential detours can't take a primary road's traffic
        for x in d["detours"]:
            assert x["max_vc"] <= 1.25                     # nothing pushed far past capacity
    assert plan["capacity_note"]
    assert plan["comparison"]["reroutz"]["added_vehicle_hours"] < 100   # sane numbers, not thousands


def test_absorbable_vph_counts_shared_roads_once():
    from reroutz.optimizer.planner import absorbable_vph

    e1, e2, e3 = (1, 2, 0), (2, 4, 0), (1, 3, 0)
    e4 = (3, 4, 0)
    states = {e: EdgeState(e, 100.0, 10.0, 500.0, 300.0) for e in (e1, e2, e3, e4)}   # 300 spare each at 1.2 x cap
    a = Detour([1, 2, 4], [e1, e2], {e1: 100.0, e2: 100.0}, 20.0)
    b = Detour([1, 3, 4], [e3, e4], {e3: 100.0, e4: 100.0}, 20.0)
    assert absorbable_vph([a], states, 1, 4) == pytest.approx(300.0)
    assert absorbable_vph([a, b], states, 1, 4) == pytest.approx(600.0)
