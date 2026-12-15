"""
SQLite store, replacing the Live_Incidents.csv file.

SQLite ships with Python, needs no server and handles our write volume
easily. Writes go through one lock and the database runs in WAL mode, so the
API can read while the incident poller writes.

Rows returned for incidents use the same column names as the old CSV
(latitude, start_datetime, ...), so the frontend didn't need to change.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id                    TEXT PRIMARY KEY,
    source                TEXT NOT NULL DEFAULT 'operator',   -- operator | citizen | tomtom | import
    external_id           TEXT UNIQUE,
    event_type            TEXT NOT NULL DEFAULT 'unplanned',
    event_cause           TEXT NOT NULL DEFAULT 'others',
    priority              TEXT NOT NULL DEFAULT 'medium',
    veh_type              TEXT NOT NULL DEFAULT 'unknown',
    requires_road_closure INTEGER NOT NULL DEFAULT 0,
    latitude              REAL NOT NULL,
    longitude             REAL NOT NULL,
    endlatitude           REAL,
    endlongitude          REAL,
    address               TEXT DEFAULT '',
    corridor              TEXT DEFAULT 'unknown',
    junction              TEXT DEFAULT 'unknown',
    zone                  TEXT DEFAULT 'unknown',
    description           TEXT DEFAULT '',
    status                TEXT NOT NULL DEFAULT 'open',       -- open | resolved
    start_datetime        TEXT NOT NULL,
    end_datetime          TEXT,
    resolved_datetime     TEXT,
    modified_datetime     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);

CREATE TABLE IF NOT EXISTS traffic_readings (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    u                   INTEGER NOT NULL,
    v                   INTEGER NOT NULL,
    k                   INTEGER NOT NULL,
    current_speed_kph   REAL NOT NULL,
    free_flow_speed_kph REAL NOT NULL,
    confidence          REAL NOT NULL,
    road_closed         INTEGER NOT NULL,
    source              TEXT NOT NULL,
    fetched_at          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_edge ON traffic_readings(u, v, k, fetched_at);

CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT,
    kind        TEXT NOT NULL,        -- diversion | deployment
    created_at  TEXT NOT NULL,
    payload     TEXT NOT NULL         -- JSON
);
CREATE INDEX IF NOT EXISTS idx_plans_incident ON plans(incident_id, kind);
"""

INCIDENT_FIELDS = [
    "id", "source", "external_id", "event_type", "event_cause", "priority", "veh_type",
    "requires_road_closure", "latitude", "longitude", "endlatitude", "endlongitude",
    "address", "corridor", "junction", "zone", "description", "status",
    "start_datetime", "end_datetime", "resolved_datetime", "modified_datetime",
]


def now_str() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00")


def new_incident_id() -> str:
    stamp = int(dt.datetime.now(dt.timezone.utc).timestamp())
    return f"EVT{stamp}-{uuid.uuid4().hex[:6]}"


class Database:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _write(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _read(self, sql: str, params: Iterable[Any] = ()) -> List[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    # ------------------------------------------------------------ incidents
    @staticmethod
    def _incident_row(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["requires_road_closure"] = bool(d["requires_road_closure"])
        # empty strings instead of None, like the CSV used to give the frontend
        return {k: ("" if v is None else v) for k, v in d.items()}

    def add_incident(self, data: Dict[str, Any]) -> Dict[str, Any]:
        stamp = now_str()
        row = {
            "id": data.get("id") or new_incident_id(),
            "source": data.get("source", "operator"),
            "external_id": data.get("external_id"),
            "event_type": data.get("event_type") or "unplanned",
            "event_cause": data.get("event_cause") or "others",
            "priority": data.get("priority") or "medium",
            "veh_type": data.get("veh_type") or "unknown",
            "requires_road_closure": int(bool(data.get("requires_road_closure"))),
            "latitude": float(data["latitude"]),
            "longitude": float(data["longitude"]),
            "endlatitude": data.get("endlatitude"),
            "endlongitude": data.get("endlongitude"),
            "address": data.get("address") or "",
            "corridor": data.get("corridor") or "unknown",
            "junction": data.get("junction") or "unknown",
            "zone": data.get("zone") or "unknown",
            "description": data.get("description") or "",
            "status": data.get("status") or "open",
            "start_datetime": data.get("start_datetime") or stamp,
            "end_datetime": data.get("end_datetime"),
            "resolved_datetime": data.get("resolved_datetime"),
            "modified_datetime": data.get("modified_datetime") or stamp,
        }
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self._write(f"INSERT INTO incidents ({cols}) VALUES ({marks})", row.values())
        return self.get_incident(row["id"])

    def upsert_external_incident(self, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Insert an incident from an outside feed once; later calls only refresh it.

        Returns the row if it was new, None if it already existed.
        """
        existing = self._read("SELECT id FROM incidents WHERE external_id = ?", (data["external_id"],))
        if existing:
            self._write(
                "UPDATE incidents SET description = ?, modified_datetime = ? WHERE external_id = ?",
                (data.get("description", ""), now_str(), data["external_id"]),
            )
            return None
        return self.add_incident(data)

    def get_incident(self, incident_id: str) -> Optional[Dict[str, Any]]:
        rows = self._read("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        return self._incident_row(rows[0]) if rows else None

    def list_incidents(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        if status:
            rows = self._read("SELECT * FROM incidents WHERE status = ? ORDER BY start_datetime", (status,))
        else:
            rows = self._read("SELECT * FROM incidents ORDER BY start_datetime")
        return [self._incident_row(r) for r in rows]

    def resolve_incident(self, incident_id: str) -> bool:
        stamp = now_str()
        cur = self._write(
            "UPDATE incidents SET status = 'resolved', end_datetime = ?, resolved_datetime = ?, "
            "modified_datetime = ? WHERE id = ?",
            (stamp, stamp, stamp, incident_id),
        )
        return cur.rowcount > 0

    def close_stale_external(self, source: str, still_active: Iterable[str]) -> int:
        """Resolve feed incidents that the feed no longer reports."""
        active = set(still_active)
        rows = self._read(
            "SELECT id, external_id FROM incidents WHERE source = ? AND status = 'open'", (source,)
        )
        closed = 0
        for r in rows:
            if r["external_id"] not in active:
                closed += int(self.resolve_incident(r["id"]))
        return closed

    def incident_count(self) -> int:
        return self._read("SELECT COUNT(*) AS n FROM incidents")[0]["n"]

    def import_csv(self, csv_path: Path | str) -> int:
        """One-off import of the old Live_Incidents.csv (rows already present are skipped)."""
        path = Path(csv_path)
        if not path.is_file():
            return 0
        added = 0
        with path.open(newline="", encoding="utf-8") as fh:
            for rec in csv.DictReader(fh):
                if not rec.get("id") or not rec.get("latitude") or not rec.get("longitude"):
                    continue
                if self.get_incident(rec["id"]):
                    continue
                rec = {k: (v if v != "" else None) for k, v in rec.items()}
                rec["requires_road_closure"] = str(rec.get("requires_road_closure")).lower() in {"true", "1", "yes"}
                rec["source"] = "import"
                self.add_incident(rec)
                added += 1
        return added

    # ------------------------------------------------------------ traffic readings
    def record_reading(self, edge, reading) -> None:
        u, v, k = edge
        self._write(
            "INSERT INTO traffic_readings (u, v, k, current_speed_kph, free_flow_speed_kph, confidence, "
            "road_closed, source, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (u, v, k, reading.current_speed_kph, reading.free_flow_speed_kph, reading.confidence,
             int(reading.road_closed), reading.source, reading.fetched_at),
        )

    def reading_count(self, source: Optional[str] = None) -> int:
        if source:
            return self._read("SELECT COUNT(*) AS n FROM traffic_readings WHERE source = ?", (source,))[0]["n"]
        return self._read("SELECT COUNT(*) AS n FROM traffic_readings")[0]["n"]

    # ------------------------------------------------------------ plans
    def save_plan(self, incident_id: Optional[str], kind: str, payload: Dict[str, Any]) -> int:
        cur = self._write(
            "INSERT INTO plans (incident_id, kind, created_at, payload) VALUES (?, ?, ?, ?)",
            (incident_id, kind, now_str(), json.dumps(payload)),
        )
        return int(cur.lastrowid)

    def latest_plan(self, incident_id: str, kind: str) -> Optional[Dict[str, Any]]:
        rows = self._read(
            "SELECT * FROM plans WHERE incident_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
            (incident_id, kind),
        )
        if not rows:
            return None
        d = dict(rows[0])
        d["payload"] = json.loads(d["payload"])
        return d
