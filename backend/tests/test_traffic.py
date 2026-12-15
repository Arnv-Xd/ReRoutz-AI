import datetime as dt

import pytest

from conftest import latlon, make_grid, node_id
from reroutz.graph.store import GraphStore
from reroutz.traffic.cache import TTLCache
from reroutz.traffic.models import SegmentReading
from reroutz.traffic.service import TrafficService
from reroutz.traffic.simulated import SimulatedTraffic
from reroutz.traffic.tomtom import TomTomClient, TomTomUnavailable


class FakeClock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeResponse:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


FLOW_OK = FakeResponse(200, {"flowSegmentData": {
    "currentSpeed": 12, "freeFlowSpeed": 40, "confidence": 0.9, "roadClosure": False,
}})


def test_reading_congestion():
    r = SegmentReading(12, 40, 0.9, False, "tomtom", 0)
    assert r.congestion == pytest.approx(0.7)
    assert SegmentReading(12, 40, 0.9, True, "tomtom", 0).congestion == 1.0


def test_ttl_cache_expires():
    clock = FakeClock()
    cache = TTLCache(ttl_s=60, clock=clock)
    cache.put("a", 1)
    clock.t += 59
    assert cache.get("a") == 1
    clock.t += 2
    assert cache.get("a") is None


def test_tomtom_parses_and_caches():
    session = FakeSession([FLOW_OK])
    client = TomTomClient("key", session=session, clock=FakeClock())
    first = client.flow_segment(12.97, 77.59)
    second = client.flow_segment(12.97001, 77.59001)   # same ~11 m cell
    assert first.source == "tomtom" and first.congestion == pytest.approx(0.7)
    assert second == first
    assert session.calls == 1


def test_tomtom_daily_budget():
    session = FakeSession([FLOW_OK])
    client = TomTomClient("key", daily_budget=2, session=session, clock=FakeClock())
    client.flow_segment(12.90, 77.50)
    client.flow_segment(12.91, 77.50)
    with pytest.raises(TomTomUnavailable):
        client.flow_segment(12.92, 77.50)
    assert session.calls == 2


def test_tomtom_backs_off_after_429():
    clock = FakeClock()
    session = FakeSession([FakeResponse(429), FLOW_OK])
    client = TomTomClient("key", cooldown_s=600, session=session, clock=clock)
    with pytest.raises(TomTomUnavailable):
        client.flow_segment(12.97, 77.59)
    assert not client.available
    with pytest.raises(TomTomUnavailable):
        client.flow_segment(12.98, 77.59)
    assert session.calls == 1          # no call made while cooling down
    clock.t += 601
    assert client.flow_segment(12.98, 77.59).source == "tomtom"


def test_simulated_peak_is_worse_than_night():
    sim = SimulatedTraffic(jitter=0)
    primary = {"highway": "primary", "speed_kph": 50}
    peak = dt.datetime(2026, 12, 14, 18, 30)    # Monday evening
    night = dt.datetime(2026, 12, 14, 3, 0)
    sunday_peak = dt.datetime(2026, 12, 13, 18, 30)
    assert sim.congestion(primary, peak) > sim.congestion(primary, sunday_peak) > sim.congestion(primary, night)
    residential = {"highway": "residential", "speed_kph": 30}
    assert sim.congestion(primary, peak) > sim.congestion(residential, peak)


def test_service_falls_back_to_simulated_when_live_fails():
    store = GraphStore(make_grid())
    session = FakeSession([FakeResponse(503)])
    live = TomTomClient("key", session=session, clock=FakeClock())
    recorded = []
    svc = TrafficService(store, live=live, on_reading=lambda e, r: recorded.append(r))
    edge = (node_id(0, 0), node_id(0, 1), 0)
    reading = svc.edge_reading(edge)
    assert reading.source == "simulated"
    assert recorded == [reading]


def test_congestion_changes_the_route():
    store = GraphStore(make_grid(rows=3, cols=3))
    a, b = node_id(0, 0), node_id(0, 2)
    straight, _ = store.shortest_path(a, b)
    assert straight == [node_id(0, 0), node_id(0, 1), node_id(0, 2)]

    # the top road crawls at 5 km/h; every other road keeps its free speed
    class Jam(SimulatedTraffic):
        def reading(self, edge_data, when=None, edge_id=None):
            r = super().reading(edge_data, when, edge_id)
            slow = edge_id is not None and {edge_id[0], edge_id[1]} <= {a, node_id(0, 1), b}
            speed = 5.0 if slow else r.free_flow_speed_kph
            return SegmentReading(speed, r.free_flow_speed_kph, 1.0, False, "simulated", 0)

    svc = TrafficService(store, simulated=Jam())
    overrides = svc.travel_time_overrides(store.G.edges(keys=True), when=dt.datetime(2026, 12, 14, 18))
    detour, _ = store.shortest_path(a, b, overrides=overrides)
    assert detour != straight
    assert node_id(1, 1) in detour


def test_readings_around_for_map(store):
    svc = TrafficService(store)
    rows = svc.readings_around(*latlon(2, 2), radius_m=150, major_only=False)
    assert rows and {"coordinates", "congestion", "source", "road"} <= set(rows[0])
