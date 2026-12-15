import datetime as dt

import numpy as np
import pytest

from conftest import between, latlon, make_grid
from reroutz.deploy.planner import (
    ControlPoint,
    _Posts,
    expected_impact,
    plan_deployment,
    prune_by_clearance,
)
from reroutz.deploy.stations import Station
from reroutz.graph.store import GraphStore
from reroutz.ml.clearance_model import EDGES, ClearanceModel
from reroutz.ml.survival import SurvivalCurve
from reroutz.optimizer.planner import plan_diversion
from reroutz.traffic.service import TrafficService
from test_upstream import arterial_grid

# a minor breakdown, usually gone within minutes (the test grid is small, so officers arrive in seconds)
SHORT = SurvivalCurve([(0, 1.0), (5, 0.3), (60, 0.05), (10080, 0.0)])
LONG = SurvivalCurve([(0, 1.0), (240, 0.8), (720, 0.4), (10080, 0.0)])     # a big accident


# ------------------------------------------------------------------ the curve itself

def test_curve_matches_the_models_own_quantiles_and_mean():
    rng = np.random.default_rng(0)
    surv = np.cumprod(1 - rng.uniform(0.05, 0.4, size=(5, len(EDGES) - 1)), axis=1)
    for row in surv:
        curve = SurvivalCurve.from_model(EDGES, row)
        for q in (0.5, 0.9):
            assert curve.quantile(q) == pytest.approx(ClearanceModel.quantile_minutes(row[None, :], q)[0])
        assert curve.mean() == pytest.approx(ClearanceModel.restricted_mean(row[None, :])[0])


def test_interpolation():
    assert SHORT.at(0) == 1.0
    assert SHORT.at(2.5) == pytest.approx(0.65)
    assert SHORT.at(5) == pytest.approx(0.3)
    assert SHORT.at(1e9) == 0.0


def test_conditioning_on_elapsed_time():
    later = LONG.given_elapsed(240)
    assert later.at(0) == 1.0
    for t in (30, 200, 480, 2000):
        assert later.at(t) == pytest.approx(LONG.at(240 + t) / LONG.at(240))
    assert LONG.given_elapsed(0) is LONG
    # an incident that has already lasted 4 hours is expected to last longer from here than a fresh one
    assert later.quantile(0.5) > LONG.quantile(0.5) - 240


def test_reaches():
    assert SHORT.reaches(0.5) and SHORT.reaches(0.9)
    stuck = SurvivalCurve([(0, 1.0), (10080, 0.7)])        # most incidents like this never close within a week
    assert not stuck.reaches(0.5)
    assert stuck.reaches(0.2)


def test_mean_over_a_horizon():
    flat = SurvivalCurve([(0, 1.0), (10080, 1.0)])
    assert flat.mean(720) == pytest.approx(720)
    assert SHORT.mean(5) == pytest.approx(5 * (1 + 0.3) / 2)
    assert SHORT.mean(None) == pytest.approx(SHORT.mean())
    assert LONG.mean(720) < LONG.mean()


# ------------------------------------------------------------------ decisions

def station(name, rc):
    lat, lon = latlon(*rc)
    return Station(name, lat, lon, incidents=100, officers_available=20)


def peak_plan():
    store = arterial_grid()
    plan = plan_diversion(store, between((3, 3), (3, 4)), traffic=TrafficService(store),
                          when=dt.datetime(2026, 12, 14, 14, 30), radius_m=1500, closure="full")
    return store, plan


def clearance_from(curve):
    return {"median_minutes": curve.quantile(0.5), "p90_minutes": curve.quantile(0.9),
            "expected_minutes": curve.mean(), "survival_curve": curve.points()}


def test_short_incident_gets_only_the_site_team():
    store, plan = peak_plan()
    stations = [station("A", (0, 0)), station("B", (6, 6))]
    full = plan_deployment(store, plan, stations)
    short = plan_deployment(store, plan, stations, clearance=clearance_from(SHORT))

    assert short["total_officers"] < full["total_officers"]
    assert all(p["kind"].startswith("incident") for p in short["control_points"])
    assert short["skipped_points"]
    assert any("skipped" in n for n in short["notes"])
    assert short["relief_officers"] == 0


def test_long_incident_keeps_every_post_and_asks_for_relief():
    store, plan = peak_plan()
    stations = [station("A", (0, 0)), station("B", (6, 6))]
    full = plan_deployment(store, plan, stations)
    long = plan_deployment(store, plan, stations, clearance=clearance_from(LONG))

    assert long["total_officers"] == full["total_officers"]
    assert long["skipped_points"] == []
    assert long["relief_officers"] == long["total_officers"]
    assert any("relief" in n for n in long["notes"])
    assert all(any("chance the road is still blocked" in r for r in p["reasons"])
               for p in long["control_points"] if p["officers"])


def test_turns_go_with_their_split():
    store = GraphStore(make_grid(5, 5))
    n = store.nearest_node
    posts = _Posts(store)
    split = posts.add("upstream_split", n(*latlon(0, 0)), 1, 2, ["split"])
    turn = posts.add("turn", n(*latlon(2, 2)), 1, 0, ["turn"], depends_on=[split.node])
    sign = posts.add("sign", n(*latlon(3, 3)), 0, 0, ["sign"], signs=1, depends_on=[split.node])
    split.assigned = [{"station": "far", "officers": 1, "eta_min": 30.0}]     # ready at 35 min
    turn.assigned = [{"station": "near", "officers": 1, "eta_min": 1.0}]      # ready at 6 min

    curve = SurvivalCurve([(0, 1.0), (10, 0.8), (30, 0.4), (10080, 0.0)])
    kept, skipped = prune_by_clearance(posts.points, curve)
    assert kept == []
    assert [p.kind for p in skipped] == ["upstream_split", "turn", "sign"]
    assert "not being set up" in turn.reasons[-1]


def test_site_is_never_skipped():
    store = GraphStore(make_grid(3, 3))
    site = ControlPoint("incident", 0, 0.0, 0.0, 2, 2, [])
    site.assigned = [{"station": "far", "officers": 2, "eta_min": 120.0}]
    kept, skipped = prune_by_clearance([site], SHORT)
    assert kept == [site] and skipped == []


def test_expected_impact_scales_with_duration():
    store, plan = peak_plan()
    dep = plan_deployment(store, plan, [station("A", (0, 0))], clearance=clearance_from(LONG))
    short = expected_impact(plan, dep, {"expected_minutes": 30})
    long = expected_impact(plan, dep, {"expected_minutes": 300})
    capped = expected_impact(plan, dep, {"expected_minutes": 7 * 24 * 60})
    assert capped["expected_blocked_hours"] == 12
    assert long["vehicles_rerouted"] == pytest.approx(10 * short["vehicles_rerouted"], rel=0.01)
    assert long["officer_hours"] == pytest.approx(10 * short["officer_hours"], rel=0.01)
    assert expected_impact(plan, dep, None) is None
