import pandas as pd

from reroutz import analytics


def records():
    return pd.DataFrame([
        # 08:00 IST Monday, cleared in 30 min
        {"id": 1, "start_datetime": "2024-03-04T02:30:00Z", "closed_datetime": "2024-03-04T03:00:00Z",
         "event_cause": "vehicle_breakdown", "priority": "high", "corridor": "Mysore Road"},
        # cleared in 90 min
        {"id": 2, "start_datetime": "2024-03-05T10:00:00Z", "resolved_datetime": "2024-03-05T11:30:00Z",
         "event_cause": "accident", "priority": "low", "corridor": "Non-corridor"},
        # auto-closed: no close time recorded
        {"id": 3, "start_datetime": "2024-03-06T10:00:00Z", "event_cause": None, "priority": None,
         "corridor": "unknown", "status": "closed"},
        # no start time: left out, not given a made-up date
        {"id": 4, "start_datetime": None, "event_cause": "accident", "priority": "high", "corridor": "Mysore Road"},
    ])


def test_nothing_is_invented():
    s = analytics.summary(records())
    assert s["incident_count_in_window"] == 3
    assert {"priority": "Not recorded", "count": 1} in s["priority_distribution"]
    assert {"event_cause": "Not recorded", "count": 1} in s["incident_type_breakdown"]
    # placeholders are not hotspots, and place names keep their spelling
    assert s["top_hotspot_corridors"] == [{"corridor": "Mysore Road", "count": 1}]


def test_clearance_uses_only_recorded_closes():
    s = analytics.summary(records())
    assert s["clearance_summary"] == {"with_recorded_close": 2, "median_minutes": 60.0}
    assert s["clearance_trend"] == []          # fewer than 5 closed incidents in the week


def test_heatmap_is_in_bengaluru_time():
    s = analytics.summary(records())
    assert {"day_of_week": "Monday", "hour": 8, "count": 1} in s["temporal_pattern_heatmap"]


def test_date_window():
    s = analytics.summary(records(), start_date="2024-03-05", end_date="2024-03-05")
    assert s["incident_count_in_window"] == 1
    assert analytics.summary(records(), start_date="2030-01-01") == analytics.empty()
