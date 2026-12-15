"""
app_integrated.py
===================
ReRoutz AI FastAPI backend: incidents (SQLite), road graph routing,
live traffic, deployment predictions and dataset analytics.
"""

import asyncio
import math
import os
import time
from contextlib import asynccontextmanager
from typing import List, Literal, Optional

# joblib (used by scikit-learn) tries to count physical cores with a Windows tool
# that is often missing and prints a long warning; tell it the count up front.
# This has to happen before anything imports scikit-learn.
os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(os.cpu_count() or 1))

import numpy as np
import pandas as pd
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import uvicorn

import deployment_service
from audit_logger import audit_logger
from reroutz import analytics
from reroutz.config import settings
from reroutz.deploy.planner import expected_impact, plan_deployment
from reroutz.deploy.stations import stations_from_dataset
from reroutz.geo import bbox
from reroutz.graph.naive_diversion import cluster_diversions, route_avoiding
from reroutz.graph.patrol import plan_patrol
from reroutz.graph.store import GraphStore
from reroutz.ml.clearance_data import features_for
from reroutz.ml.clearance_model import EDGES, ClearanceModel
from reroutz.ml.survival import SurvivalCurve
from reroutz.optimizer.planner import plan_diversion
from reroutz.realtime.feed import sync_feed
from reroutz.realtime.hub import EventHub
from reroutz.storage.db import Database
from reroutz.traffic.service import TrafficService
from reroutz.traffic.tomtom import TomTomClient

# ─── Path Configurations ───
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

def get_valid_path(filename: str) -> str:
    parent_path = os.path.abspath(os.path.join(BASE_DIR, "..", "Data", filename))
    curr_path = os.path.abspath(os.path.join(BASE_DIR, "Data", filename))
    if os.path.exists(parent_path):
        return parent_path
    elif os.path.exists(curr_path):
        return curr_path
    data_dir = os.path.abspath(os.path.join(BASE_DIR, "..", "Data"))
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, filename)

DATA_PATH = get_valid_path("Dataset.csv")
LIVE_DATA_PATH = get_valid_path("Live_Incidents.csv")
PROCESSED_DATA_PATH = os.path.join(BASE_DIR, "processed_data.csv")

print(f"📁 Historical Dataset (Training/Similarity): {DATA_PATH}")
print(f"📁 Incident database: {settings.database_path}")

db = Database(settings.database_path)
if db.incident_count() == 0:
    imported = db.import_csv(LIVE_DATA_PATH)
    if imported:
        print(f"Imported {imported} incidents from {LIVE_DATA_PATH} into {settings.database_path}")

# ==========================================
# DATA MODELS
# ==========================================

class Point(BaseModel):
    lat: float
    lon: float

class ClusterRequest(BaseModel):
    target: Point
    active_cluster: List[Point]

class RouteDiversionRequest(BaseModel):
    start: Point
    end: Point
    blocking_incidents: List[Point]

class PatrolPoint(BaseModel):
    incident_id: str = "unknown"
    lat: float
    lon: float

class PatrolRouteRequest(BaseModel):
    start_point: Optional[PatrolPoint] = None
    active_cluster: List[PatrolPoint]

class PlanDiversionRequest(BaseModel):
    incident: Point
    incident_id: Optional[str] = None
    active_cluster: List[Point] = []
    k: int = 3
    use_traffic: bool = True
    closure: Literal["full", "partial"] = "full"


class PlanResponseRequest(BaseModel):
    incident: Point
    incident_id: Optional[str] = None
    active_cluster: List[Point] = []
    event_cause: str = "others"
    event_type: str = "unplanned"
    priority: str = "High"
    veh_type: Optional[str] = None
    requires_road_closure: bool = False
    description: str = ""
    start_datetime: Optional[str] = None
    k: int = 3
    use_traffic: bool = True


class ClearanceRequest(BaseModel):
    event_cause: str = "others"
    event_type: str = "unplanned"
    priority: str = "High"
    veh_type: Optional[str] = None
    requires_road_closure: bool = False
    description: str = ""
    start_datetime: Optional[str] = None


class CreateIncidentRequest(BaseModel):
    lat: float
    lon: float
    event_type: Optional[str] = "unplanned"
    event_cause: Optional[str] = "traffic_jam"
    priority: Optional[str] = "medium"
    veh_type: Optional[str] = "unknown"
    requires_road_closure: Optional[bool] = False
    corridor: Optional[str] = "unknown"
    junction: Optional[str] = "unknown"
    zone: Optional[str] = "unknown"
    description: Optional[str] = ""

# ==========================================
# 2. FASTAPI SERVER CONFIGURATION
# ==========================================
hub = EventHub()


async def poll_tomtom_incidents():
    """Pull TomTom incidents for the whole graph area every few minutes."""
    s, w, n, e = bbox(settings.graph_center_lat, settings.graph_center_lon, settings.graph_radius_m)
    while True:
        live = traffic.live if traffic else None
        if live is not None and live.available:
            try:
                features = await asyncio.to_thread(live.incidents, (w, s, e, n))
                result = await asyncio.to_thread(sync_feed, db, features)
                for row in result["new"]:
                    hub.publish("incident_created", incident=row)
                if result["new"] or result["closed"]:
                    hub.publish("feed_synced", new=len(result["new"]), closed=result["closed"], active=result["active"])
            except Exception as exc:
                print(f"TomTom incident poll failed: {exc}")
        await asyncio.sleep(settings.incident_poll_interval_s)


@asynccontextmanager
async def lifespan(_app):
    tasks = [asyncio.create_task(hub.pump())]
    if traffic is not None and traffic.live is not None:
        tasks.append(asyncio.create_task(poll_tomtom_incidents()))
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="ReRoutz AI Backend", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins) or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

store: Optional[GraphStore] = None
if settings.skip_graph_load:
    print("SKIP_GRAPH_LOAD is set, routing endpoints are disabled")
else:
    print(f"Loading OSM drive graph ({settings.graph_radius_m} m around the centre)...")
    store = GraphStore.from_osm(settings.graph_center_lat, settings.graph_center_lon, settings.graph_radius_m)
    print(f"Graph ready: {store.G.number_of_nodes()} nodes, {store.G.number_of_edges()} edges")

traffic: Optional[TrafficService] = None
if store is not None:
    live_client = None
    if settings.tomtom_api_key:
        live_client = TomTomClient(
            settings.tomtom_api_key,
            daily_budget=settings.tomtom_daily_budget,
            cache_ttl_s=settings.traffic_cache_ttl_s,
        )
    traffic = TrafficService(
        store,
        live=live_client,
        # keep every real TomTom reading; simulated ones are not worth storing
        on_reading=lambda edge, r: db.record_reading(edge, r) if r.source == "tomtom" else None,
    )
    print(f"Traffic mode: {traffic.mode}")

deployment_service.load_models()

stations = stations_from_dataset(DATA_PATH)
print(f"{len(stations)} traffic police stations placed from the incident dataset")

clearance_model: Optional[ClearanceModel] = None
CLEARANCE_MODEL_PATH = settings.artifacts_dir / "clearance" / "clearance_model.joblib"
# an incident started longer ago than this is a replay from the dataset, not a live one
MAX_ELAPSED_MIN = 12 * 60
if CLEARANCE_MODEL_PATH.is_file():
    try:
        clearance_model = ClearanceModel.load(CLEARANCE_MODEL_PATH)
        print("Clearance-time model loaded")
    except Exception as exc:
        print(f"Could not load clearance model ({exc}); run train_clearance_model.py")
else:
    print("No clearance model yet; run train_clearance_model.py")
app.include_router(deployment_service.router)

# ==========================================
# 3. ROUTE DEFINITIONS
# ==========================================

@app.get("/health")
def health():
    """Report what is actually loaded instead of a fixed 'ok'."""
    graph_loaded = store is not None
    models_loaded = deployment_service.models_loaded()
    body = {
        "status": "ok" if (graph_loaded and models_loaded) else "degraded",
        "graph": {
            "loaded": graph_loaded,
            "nodes": store.G.number_of_nodes() if graph_loaded else 0,
            "edges": store.G.number_of_edges() if graph_loaded else 0,
        },
        "deployment_models_loaded": models_loaded,
        "clearance_model_loaded": clearance_model is not None,
        "police_stations": len(stations),
        "websocket_clients": hub.clients,
        "traffic_mode": traffic.mode if traffic else "unavailable",
        "tomtom_calls_today": traffic.live.calls_today if traffic and traffic.live else 0,
        "open_incidents": len(db.list_incidents(status="open")),
        "stored_live_readings": db.reading_count("tomtom"),
    }
    return JSONResponse(content=body, status_code=200 if graph_loaded else 503)

@app.get("/get-dataset")
def get_dataset():
    return {"status": "success", "data": db.list_incidents()}


@app.post("/create-incident")
def create_incident(payload: CreateIncidentRequest):
    row = db.add_incident({
        "latitude": payload.lat,
        "longitude": payload.lon,
        "endlatitude": payload.lat,
        "endlongitude": payload.lon,
        "event_type": payload.event_type,
        "event_cause": payload.event_cause,
        "priority": payload.priority,
        "veh_type": payload.veh_type,
        "requires_road_closure": payload.requires_road_closure,
        "corridor": payload.corridor,
        "junction": payload.junction,
        "zone": payload.zone,
        "address": payload.corridor or "Bengaluru Urban",
        "description": payload.description or f"{payload.event_cause} at {payload.corridor}",
    })
    hub.publish("incident_created", incident=row)
    return {"status": "success", "incident": row}


@app.post("/resolve-incident/{incident_id}")
def resolve_incident(incident_id: str):
    if not db.resolve_incident(incident_id):
        return {"status": "error", "message": f"Incident {incident_id} not found."}
    hub.publish("incident_resolved", incident_id=incident_id)
    return {"status": "success", "message": f"Incident {incident_id} resolved."}


@app.post("/calculate-cluster-diversion")
def calculate_cluster_diversion(req: ClusterRequest):
    if store is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    t0 = time.monotonic()
    manifest = cluster_diversions(
        store,
        (req.target.lat, req.target.lon),
        [(p.lat, p.lon) for p in req.active_cluster],
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000)
    success_count = len([m for m in manifest if m.get("status") == "success"])
    gridlock_count = len([m for m in manifest if m.get("status") == "gridlock"])

    audit_logger.log("diversion_query", {
        "target_lat": req.target.lat,
        "target_lon": req.target.lon,
        "cluster_size": len(req.active_cluster),
        "total_diversions_found": success_count,
        "gridlock_count": gridlock_count,
        "response_time_ms": elapsed_ms,
    })
    return {"total_diversions": success_count, "diversions": manifest}

@app.post("/calculate-route-diversion")
def calculate_route_diversion(req: RouteDiversionRequest):
    if store is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    t0 = time.monotonic()
    result = route_avoiding(
        store,
        (req.start.lat, req.start.lon),
        (req.end.lat, req.end.lon),
        [(p.lat, p.lon) for p in req.blocking_incidents],
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000)

    audit_logger.log("route_query", {
        "start_lat": req.start.lat,
        "start_lon": req.start.lon,
        "end_lat": req.end.lat,
        "end_lon": req.end.lon,
        "blocking_incidents_count": len(req.blocking_incidents),
        "route_status": result.get("status"),
        "response_time_ms": elapsed_ms,
    })
    return result

@app.post("/plan-diversion")
def plan_diversion_endpoint(req: PlanDiversionRequest):
    """Capacity-aware diversion plan: detours, traffic split and comparison with the naive plan."""
    if store is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    target = (req.incident.lat, req.incident.lon)
    others = [(p.lat, p.lon) for p in req.active_cluster if (p.lat, p.lon) != target]
    plan = plan_diversion(
        store,
        target,
        others,
        traffic=traffic if req.use_traffic else None,
        k=max(1, min(req.k, 5)),
        closure=req.closure,
    )
    if plan["status"] == "success" and req.incident_id:
        plan["plan_id"] = db.save_plan(req.incident_id, "diversion", plan)

    audit_logger.log("diversion_plan", {
        "incident_id": req.incident_id,
        "status": plan["status"],
        "vehicle_hours_saved_vs_naive": (plan.get("comparison") or {}).get("vehicle_hours_saved_vs_naive"),
        "response_time_ms": plan.get("compute_ms"),
    })
    return plan


@app.post("/predict-clearance")
def predict_clearance(req: ClearanceRequest):
    """How long an incident is likely to last (survival model on historical incidents)."""
    if clearance_model is None:
        return JSONResponse(status_code=503, content={
            "status": "error", "message": "Clearance model not trained. Run: python train_clearance_model.py",
        })
    return {"status": "success", **_clearance_estimate(req.model_dump(), _minutes_since(req.start_datetime))}


def _clearance_estimate(incident: dict, elapsed_min: float = 0.0) -> Optional[dict]:
    """Clearance prediction from now on; for an incident already `elapsed_min` old,
    the survival curve is conditioned on it having lasted that long."""
    if clearance_model is None:
        return None
    surv = clearance_model.survival(features_for(incident))[0]
    curve = SurvivalCurve.from_model(EDGES, surv).given_elapsed(elapsed_min)
    return {
        "elapsed_minutes": round(elapsed_min, 1),
        # None when that share doesn't clear within the model's one-week range at all
        "median_minutes": round(curve.quantile(0.5), 1) if curve.reaches(0.5) else None,
        "p90_minutes": round(curve.quantile(0.9), 1) if curve.reaches(0.9) else None,
        "expected_minutes": round(curve.mean(), 1),
        "probability_cleared_within_1h": round(1.0 - curve.at(60), 3),
        "survival_curve": curve.points(),
    }


def _minutes_since(start: Optional[str]) -> float:
    """How long ago the incident started. Old records (replays from the dataset)
    and unparseable times count as new incidents."""
    if not start:
        return 0.0
    ts = pd.to_datetime(start, utc=True, errors="coerce")
    if pd.isna(ts):
        return 0.0
    minutes = (pd.Timestamp.now(tz="UTC") - ts).total_seconds() / 60
    return minutes if 0 < minutes <= MAX_ELAPSED_MIN else 0.0


@app.post("/plan-response")
def plan_response(req: PlanResponseRequest):
    """Everything for one incident: diversion plan, expected duration and deployment order."""
    if store is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    target = (req.incident.lat, req.incident.lon)
    others = [(p.lat, p.lon) for p in req.active_cluster if (p.lat, p.lon) != target]
    diversion = plan_diversion(store, target, others, traffic=traffic if req.use_traffic else None,
                               k=max(1, min(req.k, 5)),
                               closure="full" if req.requires_road_closure else "partial")
    clearance = _clearance_estimate(req.model_dump(), _minutes_since(req.start_datetime))
    deployment = impact = None
    if diversion["status"] == "success":
        deployment = plan_deployment(store, diversion, stations, priority=req.priority,
                                     clearance=clearance)
        impact = expected_impact(diversion, deployment, clearance)
        if req.incident_id:
            db.save_plan(req.incident_id, "diversion", diversion)
            db.save_plan(req.incident_id, "deployment", deployment)
            hub.publish("plan_ready", incident_id=req.incident_id,
                        officers=deployment["total_officers"] if deployment else None)

    audit_logger.log("incident_response_plan", {
        "incident_id": req.incident_id,
        "diversion_status": diversion["status"],
        "officers": deployment["total_officers"] if deployment else None,
        "vehicle_hours_saved_vs_naive": (diversion.get("comparison") or {}).get("vehicle_hours_saved_vs_naive"),
    })
    return {"status": diversion["status"], "diversion": diversion, "clearance": clearance,
            "deployment": deployment, "impact": impact}


@app.post("/optimize-patrol-route")
def optimize_patrol_route(req: PatrolRouteRequest):
    if store is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})

    t0 = time.monotonic()
    points = list(req.active_cluster)
    if req.start_point:
        # the start point goes first, without visiting it twice
        points = [p for p in points if p.incident_id != req.start_point.incident_id]
        points.insert(0, req.start_point)

    result = plan_patrol(store, [(p.lat, p.lon) for p in points])
    if result["status"] != "success":
        return result

    return {
        "status": "success",
        "ordered_incident_ids": [points[i].incident_id for i in result["order"]],
        "route_coordinates": result["route_coordinates"],
        "total_distance_m": result["total_distance_m"],
        "total_travel_time_s": result["total_travel_time_s"],
        "greedy_travel_time_s": result["greedy_travel_time_s"],
        "response_time_ms": round((time.monotonic() - t0) * 1000),
    }

@app.get("/traffic/segment")
def traffic_segment(lat: float, lon: float):
    """Live (or simulated) speed on the road nearest to a point."""
    if traffic is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    edge = store.nearest_edge(lat, lon)
    reading = traffic.edge_reading(edge)
    return {
        "status": "success",
        "road": store.road_name(edge[0], edge[1]),
        "edge": list(edge),
        "mode": traffic.mode,
        **reading.to_dict(),
    }


@app.get("/traffic/around")
def traffic_around(lat: float, lon: float, radius_m: float = 800, major_only: bool = True):
    """Congestion on roads around a point, for colouring the map."""
    if traffic is None:
        return JSONResponse(status_code=503, content={"status": "error", "message": "Road graph not loaded."})
    radius_m = max(100.0, min(radius_m, 3000.0))
    return {"status": "success", "mode": traffic.mode, "roads": traffic.readings_around(lat, lon, radius_m, major_only)}


@app.websocket("/ws")
async def events(ws: WebSocket):
    """Pushes incident_created / incident_resolved / plan_ready / feed_synced events."""
    await hub.connect(ws)
    try:
        while True:
            await ws.receive_text()      # we don't expect messages; this just waits for disconnect
    except WebSocketDisconnect:
        hub.disconnect(ws)


# ==========================================
# 4. DIRECT DATASET ANALYTICS ENDPOINT
# ==========================================
_history: Optional[pd.DataFrame] = None


def _history_df() -> pd.DataFrame:
    """The raw incident records, read once: the historical dataset and the seed live incidents."""
    global _history
    if _history is None:
        frames = [pd.read_csv(p, low_memory=False) for p in (DATA_PATH, LIVE_DATA_PATH) if p and os.path.isfile(p)]
        _history = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return _history


@app.get("/analytics-summary")
def get_analytics_summary(start_date: Optional[str] = None, end_date: Optional[str] = None):
    """Incident analytics from the records themselves, nothing filled in."""
    try:
        df = _history_df()
        return analytics.summary(df, start_date, end_date) if not df.empty else analytics.empty()
    except Exception as e:
        print(f"⚠️ Analytics calculation error: {e}")
        return analytics.empty()


@app.get("/audit-logs")
def get_audit_logs(event_type: str = None, limit: int = 50, offset: int = 0):
    from audit_logger import _build_client, _SUPABASE_AVAILABLE
    if not _SUPABASE_AVAILABLE:
        return {"status": "error", "message": "Supabase not configured", "data": [], "total": 0}
    client = _build_client()
    if client is None:
        return {"status": "error", "message": "Supabase unavailable", "data": [], "total": 0}
    try:
        query = client.table("audit_logs").select("*", count="exact").order("created_at", desc=True)
        if event_type:
            query = query.eq("event_type", event_type)
        query = query.range(offset, offset + limit - 1)
        response = query.execute()
        return {"status": "success", "data": response.data, "total": response.count if response.count is not None else len(response.data)}
    except Exception as exc:
        return {"status": "error", "message": str(exc), "data": [], "total": 0}

@app.get("/audit-logs/stats")
def get_audit_stats():
    from audit_logger import _build_client, _SUPABASE_AVAILABLE
    if not _SUPABASE_AVAILABLE:
        return {"status": "error", "counts": {}, "avg_response_ms": {}}
    client = _build_client()
    if client is None:
        return {"status": "error", "counts": {}, "avg_response_ms": {}}
    try:
        response = client.table("audit_logs").select("event_type, payload").execute()
        rows = response.data or []
        from collections import defaultdict
        counts = defaultdict(int)
        for row in rows:
            counts[row.get("event_type", "unknown")] += 1
        return {"status": "success", "total": len(rows), "counts": dict(counts), "avg_response_ms": {}}
    except Exception as exc:
        return {"status": "error", "message": str(exc), "counts": {}, "avg_response_ms": {}}

if __name__ == "__main__":
    uvicorn.run(app, host=settings.host, port=settings.port)