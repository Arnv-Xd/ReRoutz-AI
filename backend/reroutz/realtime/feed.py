"""
TomTom incidents -> ReRoutz incidents.

TomTom's icon categories are mapped onto the cause names used in the
Bengaluru dataset, so feed incidents work with the clearance model and the
rest of the app exactly like incidents typed in by an operator.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

# TomTom iconCategory -> dataset event_cause
ICON_TO_CAUSE = {
    1: "accident",
    2: "fog_low_visibility",
    3: "road_conditions",
    4: "water_logging",
    6: "congestion",
    7: "road_conditions",
    8: "road_conditions",
    9: "construction",
    11: "water_logging",
    14: "vehicle_breakdown",
}
ROAD_CLOSED_ICON = 8
MAJOR_DELAY = 3          # magnitudeOfDelay: 3 major, 4 closure / indefinite


def _position(geometry: dict) -> Optional[tuple]:
    """(lat, lon) of a Point, or the middle vertex of a LineString. TomTom gives lon first."""
    coords = (geometry or {}).get("coordinates")
    if not coords:
        return None
    if geometry.get("type") == "Point":
        lon, lat = coords[:2]
    else:
        lon, lat = coords[len(coords) // 2][:2]
    return float(lat), float(lon)


def to_incident(feature: dict) -> Optional[Dict]:
    props = feature.get("properties") or {}
    pos = _position(feature.get("geometry"))
    if pos is None or not props.get("id"):
        return None
    icon = int(props.get("iconCategory") or 0)
    magnitude = int(props.get("magnitudeOfDelay") or 0)
    events = props.get("events") or []
    text = "; ".join(e.get("description", "") for e in events if e.get("description"))
    where = " to ".join(x for x in (props.get("from"), props.get("to")) if x)
    road = ", ".join(props.get("roadNumbers") or []) or props.get("from") or "unknown"
    return {
        "external_id": f"tomtom:{props['id']}",
        "source": "tomtom",
        "latitude": pos[0],
        "longitude": pos[1],
        "event_type": "unplanned",
        "event_cause": ICON_TO_CAUSE.get(icon, "others"),
        "priority": "High" if magnitude >= MAJOR_DELAY else "Low",
        "requires_road_closure": icon == ROAD_CLOSED_ICON or magnitude == 4,
        "corridor": road,
        "address": where,
        "description": f"{text} ({where})" if where else text,
        "start_datetime": props.get("startTime"),
    }


def sync_feed(db, features: Iterable[dict]) -> dict:
    """Upsert the current feed into the database and close what disappeared.

    Returns the new incidents (for pushing to browsers) and a count of the
    ones closed because TomTom stopped reporting them.
    """
    new: List[Dict] = []
    seen: List[str] = []
    for f in features:
        inc = to_incident(f)
        if inc is None:
            continue
        seen.append(inc["external_id"])
        row = db.upsert_external_incident(inc)
        if row is not None:
            new.append(row)
    closed = db.close_stale_external("tomtom", seen)
    return {"new": new, "closed": closed, "active": len(seen)}
