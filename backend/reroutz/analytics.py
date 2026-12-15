"""
Numbers for the Analytics tab, straight from the incident records.

Nothing is filled in: a row without a start time is left out, a missing cause
or priority is counted as "Not recorded", and a chart with no data comes back
empty instead of showing made-up values. Times are Bengaluru local time.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd

from reroutz.ml.clearance_data import actual_minutes

LOCAL_TZ = "Asia/Kolkata"
NOT_RECORDED = "Not recorded"
# a week's median clearance time is shown only when this many incidents in it have a recorded close
MIN_CLOSED_PER_WEEK = 5


def _labels(series: pd.Series, tidy: bool = True) -> pd.Series:
    """Missing values become "Not recorded"; codes like traffic_jam become "Traffic jam".

    Place names are left as written (tidy=False), so "MG Road" stays "MG Road".
    """
    s = series.astype("string").str.strip()
    missing = s.isna() | s.str.lower().isin(["", "nan", "none", "null", "unknown", "non-corridor"])
    s = s.mask(missing, NOT_RECORDED)
    return s.str.replace("_", " ").str.capitalize() if tidy else s


def _counts(series: pd.Series, key: str, top: Optional[int] = None) -> list:
    vc = series.value_counts()
    if top:
        vc = vc.head(top)
    return [{key: str(k), "count": int(v)} for k, v in vc.items()]


def summary(df: pd.DataFrame, start_date: Optional[str] = None, end_date: Optional[str] = None) -> dict:
    start = pd.to_datetime(df.get("start_datetime"), errors="coerce", utc=True, format="mixed")
    df = df.assign(_start=start.dt.tz_convert(LOCAL_TZ), _cleared_min=actual_minutes(df))
    df = df[df["_start"].notna()]
    if start_date:
        df = df[df["_start"] >= pd.Timestamp(start_date, tz=LOCAL_TZ)]
    if end_date:
        df = df[df["_start"] < pd.Timestamp(end_date, tz=LOCAL_TZ) + pd.Timedelta(days=1)]
    if df.empty:
        return empty()

    day = df["_start"].dt.strftime("%Y-%m-%d")
    volume = day.value_counts().sort_index().tail(30)

    corridors = df.get("corridor", pd.Series(dtype="string"))
    corridors = _labels(corridors, tidy=False)
    corridors = corridors[corridors != NOT_RECORDED]

    closed = df[df["_cleared_min"].notna()]
    weekly = (
        closed.groupby(closed["_start"].dt.tz_localize(None).dt.to_period("W").dt.start_time)["_cleared_min"]
        .agg(["median", "size"])
        .tail(26)
    )
    weekly = weekly[weekly["size"] >= MIN_CLOSED_PER_WEEK]

    heat = df.groupby([df["_start"].dt.day_name(), df["_start"].dt.hour]).size()

    return {
        "window_start": df["_start"].min().strftime("%Y-%m-%d"),
        "window_end": df["_start"].max().strftime("%Y-%m-%d"),
        "incident_count_in_window": int(len(df)),
        "incident_volume_timeseries": [{"date": d, "count": int(c)} for d, c in volume.items()],
        "incident_type_breakdown": _counts(_labels(df.get("event_cause", pd.Series(index=df.index, dtype="string"))),
                                           "event_cause", top=8),
        "priority_distribution": _counts(_labels(df.get("priority", pd.Series(index=df.index, dtype="string"))),
                                         "priority"),
        "top_hotspot_corridors": _counts(corridors, "corridor", top=7),
        "clearance_trend": [
            {"week": w.strftime("%Y-%m-%d"), "median_minutes": round(float(r["median"]), 1), "incidents": int(r["size"])}
            for w, r in weekly.iterrows()
        ],
        "clearance_summary": {
            "with_recorded_close": int(len(closed)),
            "median_minutes": round(float(closed["_cleared_min"].median()), 1) if len(closed) else None,
        },
        "temporal_pattern_heatmap": [
            {"day_of_week": d, "hour": int(h), "count": int(c)} for (d, h), c in heat.items()
        ],
    }


def empty() -> dict:
    return {
        "window_start": None,
        "window_end": None,
        "incident_count_in_window": 0,
        "incident_volume_timeseries": [],
        "incident_type_breakdown": [],
        "priority_distribution": [],
        "top_hotspot_corridors": [],
        "clearance_trend": [],
        "clearance_summary": {"with_recorded_close": 0, "median_minutes": None},
        "temporal_pattern_heatmap": [],
    }
