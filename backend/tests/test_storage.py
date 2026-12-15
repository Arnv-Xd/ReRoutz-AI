import threading

import pytest

from reroutz.storage.db import Database
from reroutz.traffic.models import SegmentReading


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    yield d
    d.close()


def test_add_and_resolve_incident(db):
    row = db.add_incident({"latitude": 12.97, "longitude": 77.59, "event_cause": "accident",
                           "requires_road_closure": True})
    assert row["status"] == "open"
    assert row["requires_road_closure"] is True
    assert row["resolved_datetime"] == ""          # empty, not None, like the old CSV

    assert db.resolve_incident(row["id"])
    assert db.get_incident(row["id"])["status"] == "resolved"
    assert db.list_incidents(status="open") == []
    assert not db.resolve_incident("missing")


def test_ids_are_unique(db):
    ids = {db.add_incident({"latitude": 12.9, "longitude": 77.5})["id"] for _ in range(50)}
    assert len(ids) == 50


def test_external_incidents_are_not_duplicated(db):
    feed = {"external_id": "tt-1", "source": "tomtom", "latitude": 12.9, "longitude": 77.5}
    assert db.upsert_external_incident(feed) is not None
    assert db.upsert_external_incident({**feed, "description": "updated"}) is None
    assert db.incident_count() == 1

    db.upsert_external_incident({**feed, "external_id": "tt-2"})
    closed = db.close_stale_external("tomtom", still_active=["tt-2"])
    assert closed == 1
    assert [r["external_id"] for r in db.list_incidents(status="open")] == ["tt-2"]


def test_import_old_csv(db, tmp_path):
    csv_path = tmp_path / "Live_Incidents.csv"
    csv_path.write_text(
        "id,event_type,latitude,longitude,event_cause,requires_road_closure,start_datetime,status\n"
        "EVT1,unplanned,12.97,77.59,accident,True,2026-06-01 10:00:00+00,open\n"
        "EVT2,planned,12.98,77.60,procession,False,2026-06-02 10:00:00+00,resolved\n"
        ",unplanned,,,,,,\n",
        encoding="utf-8",
    )
    assert db.import_csv(csv_path) == 2
    assert db.import_csv(csv_path) == 0            # second run adds nothing
    assert db.get_incident("EVT1")["requires_road_closure"] is True


def test_traffic_readings_and_plans(db):
    reading = SegmentReading(12.0, 40.0, 0.9, False, "tomtom", 1_800_000_000.0)
    db.record_reading((1, 2, 0), reading)
    assert db.reading_count() == 1 and db.reading_count("simulated") == 0

    plan_id = db.save_plan("EVT1", "diversion", {"detours": [1, 2]})
    db.save_plan("EVT1", "diversion", {"detours": [3]})
    latest = db.latest_plan("EVT1", "diversion")
    assert latest["id"] > plan_id and latest["payload"] == {"detours": [3]}


def test_concurrent_writes(db):
    def worker():
        for _ in range(20):
            db.add_incident({"latitude": 12.9, "longitude": 77.5})

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert db.incident_count() == 160
