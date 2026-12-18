import pandas as pd

from conftest import between, latlon, make_grid
from reroutz.deploy.planner import assign_officers, control_points, plan_deployment, ControlPoint
from reroutz.deploy.stations import Station, stations_from_dataset
from reroutz.graph.store import GraphStore
from reroutz.optimizer.planner import plan_diversion


def station(name, rc, officers=6):
    lat, lon = latlon(*rc)
    return Station(name, lat, lon, incidents=100, officers_available=officers)


def test_stations_from_dataset(tmp_path):
    rows = [{"police_station": "Yelahanka", "latitude": 13.10 + i * 1e-4, "longitude": 77.59} for i in range(12)]
    rows += [{"police_station": "Tiny", "latitude": 12.9, "longitude": 77.5}] * 3       # too few incidents
    path = tmp_path / "Dataset.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    found = stations_from_dataset(path)
    assert [s.name for s in found] == ["Yelahanka"]
    assert abs(found[0].lat - 13.10055) < 1e-4


def test_control_points_follow_the_plan():
    store = GraphStore(make_grid(7, 7))
    plan = plan_diversion(store, between((3, 3), (3, 4)), radius_m=1500)
    points = control_points(store, plan, priority="High")

    site = points[0]
    assert site.kind.startswith("incident")
    assert "1 more because it is high priority" in site.reasons
    # every closed direction gets a diversion start (possibly merged into another post)
    starts = sum(p.kind.count("diversion_start") for p in points)
    assert starts == len(plan["directions"])
    assert all(p.officers >= 1 for p in points if p.kind != "sign")
    assert len({p.node for p in points}) == len(points)  # one post per junction


def test_officers_scale_with_diverted_traffic():
    store = GraphStore(make_grid(7, 7))
    plan = plan_diversion(store, between((3, 3), (3, 4)), radius_m=1500)
    calm = sum(p.officers for p in control_points(store, plan))
    for d in plan["directions"]:
        d["diverted_locally_vph"] = 2000
        for x in d["detours"]:
            x["max_vc"] = 1.4
    busy = sum(p.officers for p in control_points(store, plan))
    # 2000 veh/h needs 3 officers instead of 1, +1 for congestion, in each direction
    assert busy >= calm + 3 * len(plan["directions"])


def test_officers_for():
    from reroutz.deploy.planner import officers_for
    assert officers_for(0) == 1
    assert officers_for(700) == 1
    assert officers_for(701) == 2
    assert officers_for(5000) == 3
    assert officers_for(5000, high=2) == 2


def test_turn_posts_cover_every_busy_detour():
    from reroutz.deploy.planner import _Posts, _turns

    store = GraphStore(make_grid(5, 5))
    n = store.nearest_node
    a, b, c = n(*latlon(1, 1)), n(*latlon(1, 3)), n(*latlon(3, 3))
    detours = [
        {"flow_vph": 900, "turns": [{"node": a, "onto": "A road"}, {"node": b, "onto": "B road"}]},
        {"flow_vph": 300, "turns": [{"node": c, "onto": "C road"}]},
        {"flow_vph": 20, "turns": [{"node": n(*latlon(4, 4)), "onto": "quiet lane"}]},
    ]
    posts = _Posts(store)
    assert _turns(posts, detours, limit=2) == 2
    # the first turn of each busy detour comes before a second turn on the busiest one,
    # which only gets a sign once the officer limit is reached
    assert [(p.node, p.kind) for p in posts.points] == [(a, "turn"), (c, "turn"), (b, "sign")]
    assert posts.points[0].officers == 2       # 900 veh/h
    assert posts.points[1].officers == 1
    assert posts.points[2].officers == 0 and posts.points[2].signs == 1


def test_quiet_later_turns_get_a_sign_not_an_officer():
    from reroutz.deploy.planner import _Posts, _turns

    store = GraphStore(make_grid(5, 5))
    n = store.nearest_node
    first, second = n(*latlon(1, 1)), n(*latlon(1, 3))
    posts = _Posts(store)
    _turns(posts, [{"flow_vph": 250, "turns": [{"node": first, "onto": "A"}, {"node": second, "onto": "B"}]}], limit=6)
    assert [(p.kind, p.officers) for p in posts.points] == [("turn", 1), ("sign", 0)]


def test_a_quiet_route_gets_signs_even_at_its_first_turn():
    from reroutz.deploy.planner import _Posts, _turns

    store = GraphStore(make_grid(5, 5))
    n = store.nearest_node
    posts = _Posts(store)
    _turns(posts, [{"flow_vph": 150, "turns": [{"node": n(*latlon(1, 1)), "onto": "A"}]}], limit=6)
    assert [(p.kind, p.officers, p.signs) for p in posts.points] == [("sign", 0, 1)]


def test_quiet_partial_closure_needs_a_small_team():
    """A breakdown blocking one lane at night: no diversion, just secure the site."""
    import datetime as dt
    from reroutz.traffic.service import TrafficService

    G = make_grid(7, 7)
    for u, v, k in G.edges(keys=True):
        if G.nodes[u]["y"] == G.nodes[v]["y"] == G.nodes[303]["y"]:
            G.edges[u, v, k].update(highway="primary", lanes="4", speed_kph=50.0)
    store = GraphStore(G)
    night = dt.datetime(2026, 12, 14, 3, 0)
    plan = plan_diversion(store, between((3, 3), (3, 4)), traffic=TrafficService(store), when=night,
                          radius_m=1500, closure="partial")
    assert plan["status"] == "success"
    assert plan["diversion_needed"] is False
    out = plan_deployment(store, plan, [station("A", (0, 0))])
    assert [p["kind"] for p in out["control_points"]] == ["incident"]
    site = out["control_points"][0]
    assert site["officers"] == 3                       # 2 for the site + 1 for the merge
    assert any("merging" in r for r in site["reasons"])


def test_full_closure_at_peak_needs_more_than_partial_at_night():
    import datetime as dt
    from reroutz.traffic.service import TrafficService

    G = make_grid(7, 7)
    for u, v, k in G.edges(keys=True):
        if G.nodes[u]["y"] == G.nodes[v]["y"] == G.nodes[303]["y"]:
            G.edges[u, v, k].update(highway="primary", lanes="4", speed_kph=50.0)
    store = GraphStore(G)
    traffic = TrafficService(store)

    def officers(hour, closure):
        plan = plan_diversion(store, between((3, 3), (3, 4)), traffic=traffic,
                              when=dt.datetime(2026, 12, 14, hour, 30), radius_m=1500, closure=closure)
        return sum(p.officers for p in control_points(store, plan))

    quiet = officers(3, "partial")
    assert quiet < officers(14, "partial")
    assert quiet < officers(18, "full")


def test_nearest_station_is_sent(store):
    post = ControlPoint("incident", store.nearest_node(*latlon(0, 0)), *latlon(0, 0), officers=2, barricades=0)
    near, far = station("Near", (0, 1)), station("Far", (4, 4))
    summary = assign_officers(store, [post], [far, near])
    assert summary["assigned"] == 2
    assert [a["station"] for a in post.assigned] == ["Near"]


def test_a_post_gets_one_team_when_a_station_can_staff_it(store):
    # Near has 1 officer, Far has 6: the cheapest mix is 1 + 2, but one team of 3 from Far is better
    post = ControlPoint("incident", store.nearest_node(*latlon(0, 0)), *latlon(0, 0), officers=3, barricades=0)
    near, far = station("Near", (0, 1), officers=1), station("Far", (4, 4))
    assign_officers(store, [post], [near, far])
    assert {a["station"]: a["officers"] for a in post.assigned} == {"Far": 3}


def test_spills_over_when_no_station_has_enough(store):
    post = ControlPoint("incident", store.nearest_node(*latlon(0, 0)), *latlon(0, 0), officers=8, barricades=0)
    near, far = station("Near", (0, 1)), station("Far", (4, 4))
    summary = assign_officers(store, [post], [near, far], home=0)
    assert {a["station"]: a["officers"] for a in post.assigned} == {"Near": 6, "Far": 2}
    assert summary["lead_station"] == "Near" and summary["lead_officers"] == 6
    assert summary["support_stations"] == [{"station": "Far", "officers": 2}]


def test_home_station_leads_even_if_a_neighbour_is_a_little_closer(store):
    posts = [ControlPoint("incident", store.nearest_node(*latlon(0, 0)), *latlon(0, 0), officers=3, barricades=0),
             ControlPoint("turn", store.nearest_node(*latlon(1, 0)), *latlon(1, 0), officers=1, barricades=0)]
    home, other = station("Home", (0, 2)), station("Other", (0, 1))
    summary = assign_officers(store, posts, [home, other], home=0)
    assert all(a["station"] == "Home" for p in posts for a in p.assigned)
    assert summary["lead_officers"] == 4 and summary["support_stations"] == []
    # without a home station, the nearer one is sent
    assign_officers(store, posts, [home, other])
    assert posts[0].assigned[0]["station"] == "Other"


def test_home_officers_go_to_the_core_posts_first(store):
    # Home is right next to the turn, Other right next to the site; Home has only enough
    # officers for one post, and it should be the site, not the turn
    site = ControlPoint("incident", store.nearest_node(*latlon(0, 0)), *latlon(0, 0), officers=3, barricades=0)
    turn = ControlPoint("turn", store.nearest_node(*latlon(4, 4)), *latlon(4, 4), officers=1, barricades=0)
    home, other = station("Home", (4, 3), officers=3), station("Other", (0, 1))
    assign_officers(store, [site, turn], [home, other], home=0)
    assert site.assigned == [{"station": "Home", "officers": 3, "eta_min": site.assigned[0]["eta_min"]}]
    assert [a["station"] for a in turn.assigned] == ["Other"]


def test_home_station_is_the_nearest_area_centre(store):
    from reroutz.deploy.planner import home_station
    stations = [station("A", (0, 0)), station("B", (4, 4))]
    assert home_station(store, stations, *latlon(3, 3)) == 1
    assert home_station(store, [], *latlon(3, 3)) is None


def test_full_deployment_plan():
    store = GraphStore(make_grid(7, 7))
    plan = plan_diversion(store, between((3, 3), (3, 4)), radius_m=1500)
    stations = [station("A", (0, 0)), station("B", (6, 6)), station("C", (0, 6))]
    out = plan_deployment(store, plan, stations, priority="High",
                          clearance={"median_minutes": 400, "p90_minutes": 900})
    assert out["status"] == "success"
    assert out["total_officers"] == sum(p["officers"] for p in out["control_points"])
    assert out["dispatch"]["unfilled"] == 0
    assert any("relief" in n for n in out["notes"])
    assert out["dispatch"]["lead_station"] in {"B", "C"}        # the two centres nearest the incident
    assert out["dispatch"]["lead_officers"] > 0
    for p in out["control_points"]:
        assert sum(a["officers"] for a in p["sent_from"]) == p["officers"]
        assert p["reasons"]


def test_needs_a_successful_plan(store):
    assert plan_deployment(store, {"status": "gridlock"}, [])["status"] == "error"


def test_output_is_plain_json():
    import json
    store = GraphStore(make_grid(5, 5))
    plan = plan_diversion(store, between((2, 2), (2, 3)), radius_m=1000)
    out = plan_deployment(store, plan, [station("A", (0, 0))])
    json.dumps(out)       # raises on numpy scalars
