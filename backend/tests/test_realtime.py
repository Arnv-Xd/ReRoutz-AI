import asyncio
import json

from reroutz.geo import bbox
from reroutz.realtime.feed import sync_feed, to_incident
from reroutz.realtime.hub import EventHub
from reroutz.storage.db import Database
from reroutz.traffic.tomtom import TomTomClient

from test_traffic import FakeClock, FakeResponse, FakeSession


def feature(fid, icon=1, magnitude=2, geom=None):
    return {
        "type": "Feature",
        "geometry": geom or {"type": "Point", "coordinates": [77.6233, 12.9177]},   # lon, lat
        "properties": {
            "id": fid, "iconCategory": icon, "magnitudeOfDelay": magnitude,
            "events": [{"description": "Stationary traffic", "code": 101}],
            "from": "Silk Board", "to": "HSR Layout", "roadNumbers": ["ORR"],
            "startTime": "2026-12-15T05:00:00Z",
        },
    }


def test_feature_mapping_reads_lon_lat_correctly():
    inc = to_incident(feature("a", icon=14, magnitude=3))
    assert (inc["latitude"], inc["longitude"]) == (12.9177, 77.6233)
    assert inc["event_cause"] == "vehicle_breakdown"
    assert inc["priority"] == "High"
    assert inc["external_id"] == "tomtom:a"
    assert "Silk Board to HSR Layout" in inc["description"]


def test_linestring_uses_middle_point_and_closures():
    line = {"type": "LineString", "coordinates": [[77.60, 12.90], [77.61, 12.91], [77.62, 12.92]]}
    inc = to_incident(feature("b", icon=8, magnitude=4, geom=line))
    assert (inc["latitude"], inc["longitude"]) == (12.91, 77.61)
    assert inc["requires_road_closure"] is True
    assert to_incident({"properties": {"id": "c"}, "geometry": {}}) is None


def test_sync_feed_adds_and_closes():
    db = Database(":memory:")
    first = sync_feed(db, [feature("a"), feature("b", icon=9)])
    assert len(first["new"]) == 2 and first["closed"] == 0
    second = sync_feed(db, [feature("b", icon=9)])          # "a" cleared on TomTom's side
    assert second["new"] == [] and second["closed"] == 1
    open_ids = [r["external_id"] for r in db.list_incidents(status="open")]
    assert open_ids == ["tomtom:b"]


def test_tomtom_incidents_call():
    session = FakeSession([FakeResponse(200, {"incidents": [feature("x")]})])
    client = TomTomClient("key", session=session, clock=FakeClock())
    s, w, n, e = bbox(12.97, 77.59, 12000)
    got = client.incidents((w, s, e, n))
    assert got[0]["properties"]["id"] == "x"
    assert client.calls_today == 1


class FakeSocket:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def accept(self):
        pass

    async def send_text(self, text):
        if self.fail:
            raise RuntimeError("closed")
        self.sent.append(json.loads(text))


def test_hub_broadcasts_and_drops_dead_sockets():
    async def scenario():
        hub = EventHub()
        alive, dead = FakeSocket(), FakeSocket(fail=True)
        await hub.connect(alive)
        await hub.connect(dead)
        hub.publish("incident_created", incident={"id": "E1"})
        hub.publish("incident_resolved", incident_id="E1")
        assert await hub.flush() == 2
        return hub, alive

    hub, alive = asyncio.run(scenario())
    assert [e["type"] for e in alive.sent] == ["incident_created", "incident_resolved"]
    assert hub.clients == 1


def test_bbox_is_square_in_metres():
    s, w, n, e = bbox(12.97, 77.59, 1000)
    assert abs((n - s) * 110_574 - 2000) < 1
    assert w < 77.59 < e
