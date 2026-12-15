import { useEffect, useMemo, useState } from "react";
import {
  calculateRouteDiversion,
  getDataset,
  createIncident,
  resolveIncident,
  findSimilarIncidents,
  optimizePatrolRoute,
  planResponse,
  getTrafficAround,
  getHealth,
  connectEvents,
} from "./api/client.js";
import ResponsePlanPanel from "./components/ResponsePlanPanel.jsx";
import DiversionResultsPanel from "./components/DiversionResultsPanel.jsx";
import IncidentForm from "./components/IncidentForm.jsx";
import MapView from "./components/MapView.jsx";
import RadiusSlider from "./components/RadiusSlider.jsx";
import RoutePlannerPanel from "./components/RoutePlannerPanel.jsx";
import TimelineScrubber from "./components/TimelineScrubber.jsx";
import AnalyticsPanel from "./components/AnalyticsPanel.jsx";

const defaultForm = {
  lat: "",
  lon: "",
  event_type: "unplanned",
  event_cause: "traffic_jam",
  priority: "medium",
  veh_type: "unknown",
  requires_road_closure: false,
  corridor: "unknown",
  junction: "unknown",
  zone: "unknown",
  description: "",
};

function normalizeLiveDataset(data) {
  const now = Date.now();
  let minTime = Infinity;
  let maxTime = -Infinity;

  const incidents = (data || [])
    .map((incident, index) => {
      const rawStart = incident.start_datetime || incident.created_date || incident.datetime;
      const parsedStart = rawStart ? new Date(rawStart).getTime() : now;
      const validStart = Number.isNaN(parsedStart) ? now : parsedStart;

      const rawResolved = incident.resolved_datetime || incident.end_datetime;
      const parsedResolved = rawResolved ? new Date(rawResolved).getTime() : NaN;

      const isResolved =
        String(incident.status).toLowerCase() === "resolved" ||
        String(incident.status).toLowerCase() === "closed" ||
        Number.isFinite(parsedResolved);

      minTime = Math.min(minTime, validStart);
      maxTime = Math.max(maxTime, Math.max(parsedResolved || validStart, now));

      const lat = Number(incident.latitude ?? incident.lat);
      const lon = Number(incident.longitude ?? incident.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;

      return {
        ...incident,
        latitude: lat,
        longitude: lon,
        parsedStart: validStart,
        parsedResolved: Number.isFinite(parsedResolved) ? parsedResolved : null,
        isResolved,
        stableKey: `${String(incident.id || "live")}-${index}`,
      };
    })
    .filter(Boolean);

  const safeMin = Number.isFinite(minTime) && minTime !== Infinity ? minTime : now - 3600000 * 24;
  const safeMax = Number.isFinite(maxTime) && maxTime !== -Infinity ? maxTime : now;

  return {
    incidents,
    minTime: safeMin,
    maxTime: safeMax,
  };
}

function getDistance(lat1, lon1, lat2, lon2) {
  const radius = 6371;
  const dLat = ((lat2 - lat1) * Math.PI) / 180;
  const dLon = ((lon2 - lon1) * Math.PI) / 180;
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) *
      Math.sin(dLon / 2);
  return radius * (2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a)));
}

function getPaddedBoundingBox(a, b, paddingRatio = 0.3, minPaddingKm = 0.5) {
  const minLat = Math.min(a.lat, b.lat);
  const maxLat = Math.max(a.lat, b.lat);
  const minLon = Math.min(a.lon, b.lon);
  const maxLon = Math.max(a.lon, b.lon);

  const latSpan = maxLat - minLat;
  const lonSpan = maxLon - minLon;

  const avgLat = (minLat + maxLat) / 2;
  const kmPerDegLat = 111.0;
  const kmPerDegLon = 111.0 * Math.cos((avgLat * Math.PI) / 180);

  return {
    minLat: minLat - Math.max(latSpan * paddingRatio, minPaddingKm / kmPerDegLat),
    maxLat: maxLat + Math.max(latSpan * paddingRatio, minPaddingKm / kmPerDegLat),
    minLon: minLon - Math.max(lonSpan * paddingRatio, minPaddingKm / kmPerDegLon),
    maxLon: maxLon + Math.max(lonSpan * paddingRatio, minPaddingKm / kmPerDegLon),
  };
}

function readString(incident, keys, fallback = "unknown") {
  for (const key of keys) {
    const value = incident[key];
    if (value !== undefined && value !== null && String(value).trim() !== "") return String(value).trim();
  }
  return fallback;
}

function readBool(incident, keys) {
  for (const key of keys) {
    const value = incident[key];
    if (typeof value === "boolean") return value;
    if (typeof value === "number") return value > 0;
    if (typeof value === "string" && value.trim() !== "") {
      return ["true", "yes", "1", "y", "closed", "closure"].includes(value.trim().toLowerCase());
    }
  }
  return false;
}

function deploymentPayloadFromIncident(incident) {
  const lat = Number(incident.latitude ?? incident.lat);
  const lon = Number(incident.longitude ?? incident.lon);
  const eventCause = readString(incident, ["event_cause", "cause", "eventcause"], "traffic_jam");
  const description = readString(incident, ["description", "event_description", "details", "remarks"], eventCause);

  return {
    incident_id: String(incident.id || incident.stableKey || "unknown"),
    lat,
    lon,
    event_type: readString(incident, ["event_type", "type"], "unplanned").toLowerCase().includes("planned") ? "planned" : "unplanned",
    event_cause: eventCause,
    priority: readString(incident, ["priority", "event_priority", "severity"], "medium").toLowerCase(),
    veh_type: readString(incident, ["veh_type", "vehicle_type", "vehicle", "involved_vehicle"], "unknown"),
    requires_road_closure: readBool(incident, ["requires_road_closure", "road_closure", "is_road_closed", "road_closed"]),
    corridor: readString(incident, ["corridor", "road_name", "road", "street"], "unknown"),
    junction: readString(incident, ["junction", "junction_name", "intersection"], "unknown"),
    zone: readString(incident, ["zone", "police_zone", "area"], "unknown"),
    description,
    start_datetime: readString(incident, ["start_datetime"], "") || null,
    expected_duration_minutes: 60,
  };
}

const ROUTE_HINT = "Press the button, then click a start point and an end point on the map.";

export default function App() {
  const [allIncidents, setAllIncidents] = useState([]);
  const [minTime, setMinTime] = useState(Date.now() - 3600000 * 24);
  const [maxTime, setMaxTime] = useState(Date.now());
  const [selectedTime, setSelectedTime] = useState(Date.now());
  const [radiusKm, setRadiusKm] = useState(1.5);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [selectedName, setSelectedName] = useState("");
  const [selectedTarget, setSelectedTarget] = useState(null);
  const [clusterCount, setClusterCount] = useState(0);
  const [similarEventsResult, setSimilarEventsResult] = useState(null);
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState(defaultForm);
  const [submittingForm, setSubmittingForm] = useState(false);

  const [routeMode, setRouteMode] = useState(false);
  const [routeStart, setRouteStart] = useState(null);
  const [routeEnd, setRouteEnd] = useState(null);
  const [routeResult, setRouteResult] = useState(null);
  const [routeCalculating, setRouteCalculating] = useState(false);
  const [routeStatus, setRouteStatus] = useState(ROUTE_HINT);

  const [patrolRouteResult, setPatrolRouteResult] = useState(null);
  const [isGeneratingPatrol, setIsGeneratingPatrol] = useState(false);

  const [currentView, setCurrentView] = useState("map");

  const [responsePlan, setResponsePlan] = useState(null);
  const [showTraffic, setShowTraffic] = useState(false);
  const [trafficRoads, setTrafficRoads] = useState([]);
  const [trafficMode, setTrafficMode] = useState("");
  const [liveConnected, setLiveConnected] = useState(false);

  async function fetchDataset() {
    try {
      const result = await getDataset();
      if (result.status !== "success") throw new Error(result.message || "Could not load dataset.");
      const normalized = normalizeLiveDataset(result.data || []);
      setAllIncidents(normalized.incidents);
      setMinTime(normalized.minTime);
      setMaxTime(normalized.maxTime);
      setSelectedTime(normalized.maxTime);
      setStatus("");
      setError("");
    } catch (err) {
      setError(`Backend offline or dataset error: ${err.message}`);
      setStatus("");
    }
  }

  useEffect(() => {
    fetchDataset();
    // the WebSocket below pushes changes; this slow poll is only a safety net
    const interval = setInterval(fetchDataset, 60000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    const refreshOn = new Set(["incident_created", "incident_resolved", "feed_synced"]);
    return connectEvents(
      (event) => {
        if (refreshOn.has(event.type)) fetchDataset();
      },
      setLiveConnected,
    );
  }, []);

  useEffect(() => {
    getHealth()
      .then((h) => setTrafficMode(h.traffic_mode || ""))
      .catch(() => setTrafficMode(""));
  }, []);

  // live traffic colours around the selected incident (or the city centre), refreshed every minute
  useEffect(() => {
    if (!showTraffic) {
      setTrafficRoads([]);
      return undefined;
    }
    const lat = selectedTarget ? Number(selectedTarget.lat) : 12.9716;
    const lon = selectedTarget ? Number(selectedTarget.lon) : 77.5946;
    let cancelled = false;
    const load = () =>
      getTrafficAround(lat, lon, 1500)
        .then((res) => {
          if (!cancelled) {
            setTrafficRoads(res.roads || []);
            setTrafficMode(res.mode || "");
          }
        })
        .catch((err) => !cancelled && setError(`Traffic layer: ${err.message}`));
    load();
    const interval = setInterval(load, 60000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [showTraffic, selectedTarget]);

  const mapIncidents = useMemo(() => {
    if (!allIncidents.length) return [];
    const FIVE_MINUTES_MS = 5 * 60 * 1000;

    return allIncidents
      .filter((inc) => {
        if (inc.parsedStart && inc.parsedStart > selectedTime) {
          return false;
        }
        if (!inc.isResolved) return true;
        if (inc.parsedResolved) {
          return (selectedTime - inc.parsedResolved) <= FIVE_MINUTES_MS;
        }
        return false;
      })
      .map((inc) => ({
        ...inc,
        isActiveAtTime: !inc.isResolved || (inc.parsedResolved && inc.parsedResolved > selectedTime),
      }));
  }, [allIncidents, selectedTime]);

  const activeIncidents = useMemo(() => {
    return mapIncidents.filter((inc) => inc.isActiveAtTime);
  }, [mapIncidents]);

  function localClusterFor(lat, lon) {
    const targetLat = Number(lat);
    const targetLon = Number(lon);
    if (!Number.isFinite(targetLat) || !Number.isFinite(targetLon)) return [];

    return activeIncidents.filter((incident) => {
      const incLat = Number(incident.latitude ?? incident.lat);
      const incLon = Number(incident.longitude ?? incident.lon);
      if (!Number.isFinite(incLat) || !Number.isFinite(incLon)) return false;
      return getDistance(targetLat, targetLon, incLat, incLon) <= radiusKm;
    });
  }

  function getBlockingIncidents(a, b) {
    const bbox = getPaddedBoundingBox(a, b);
    return activeIncidents.filter((inc) => {
      const lat = Number(inc.latitude);
      const lon = Number(inc.longitude);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return false;
      return lat >= bbox.minLat && lat <= bbox.maxLat && lon >= bbox.minLon && lon <= bbox.maxLon;
    });
  }

  async function runPlanResponse(incident) {
    const lat = Number(incident.latitude ?? incident.lat);
    const lon = Number(incident.longitude ?? incident.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) throw new Error("Incident location is invalid.");
    const others = localClusterFor(lat, lon)
      .filter((i) => i.id !== incident.id)
      .map((i) => ({ lat: Number(i.latitude ?? i.lat), lon: Number(i.longitude ?? i.lon) }));
    const base = deploymentPayloadFromIncident(incident);

    setSelectedTarget({ lat, lon });
    setClusterCount(others.length + 1);
    setPatrolRouteResult(null);
    setStatus(`Planning the response for ${incident.id || "the selected point"}...`);
    const plan = await planResponse({
      incident: { lat, lon },
      incident_id: incident.id ? String(incident.id) : null,
      active_cluster: others,
      event_cause: base.event_cause,
      event_type: base.event_type,
      priority: base.priority,
      veh_type: base.veh_type,
      requires_road_closure: base.requires_road_closure,
      description: base.description,
      start_datetime: base.start_datetime,
    });
    setResponsePlan(plan);
    setStatus("");
    return plan;
  }

  async function handlePlanResponse(incident) {
    setError("");
    setSelectedName(incident.id || "Live Incident");
    clearRoute();
    try {
      await runPlanResponse(incident);
    } catch (err) {
      setError(`Could not plan response: ${err.message}`);
      setStatus("");
    }
  }

  async function handleFindSimilarEvents(incident) {
    setError("");
    setSelectedName(incident.id || "Live Incident");
    setStatus(`Searching historical matches for ${incident.id || "this incident"}...`);
    setSimilarEventsResult(null);
    try {
      const payload = deploymentPayloadFromIncident(incident);
      const result = await findSimilarIncidents({
        description: payload.description,
        event_cause: payload.event_cause,
        event_type: payload.event_type,
        lat: payload.lat,
        lon: payload.lon,
      });
      setSimilarEventsResult(result);
      setStatus("");
    } catch (err) {
      setError(`Could not find similar incidents: ${err.message}`);
      setStatus("");
    }
  }

  async function handleResolveIncident(incidentToResolve) {
    setError("");
    setStatus(`Resolving incident ${incidentToResolve.id}...`);
    try {
      if (incidentToResolve.id) {
        await resolveIncident(incidentToResolve.id);
      }
      const resolvedNow = Date.now();
      setAllIncidents((prev) =>
        prev.map((item) => {
          if (item.id === incidentToResolve.id) {
            return {
              ...item,
              status: "resolved",
              isResolved: true,
              parsedResolved: resolvedNow,
              isActiveAtTime: false,
            };
          }
          return item;
        })
      );
      handleClearAll();
      setStatus(`Incident ${incidentToResolve.id} resolved. (Visible in Red for 5 min cooldown)`);
    } catch (err) {
      setError(`Failed to resolve incident: ${err.message}`);
      setStatus("");
    }
  }

  function handleMapClick(point) {
    setForm((current) => ({ ...current, lat: point.lat.toFixed(6), lon: point.lon.toFixed(6) }));
  }

  function handleFormChange(event) {
    const { name, value, type, checked } = event.target;
    setForm((current) => ({ ...current, [name]: type === "checkbox" ? checked : value }));
  }

  async function handleFormSubmit(event) {
    event.preventDefault();
    setError("");
    setSubmittingForm(true);

    const lat = Number(form.lat);
    const lon = Number(form.lon);

    if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
      setError("Please click on the map to choose a location.");
      setSubmittingForm(false);
      return;
    }

    try {
      setStatus("Saving new live incident...");
      const res = await createIncident({
        lat,
        lon,
        event_type: form.event_type,
        event_cause: form.event_cause,
        priority: form.priority,
        veh_type: form.veh_type,
        requires_road_closure: form.requires_road_closure,
        corridor: form.corridor,
        junction: form.junction,
        zone: form.zone,
        description: form.description,
      });

      if (res.status === "success" && res.incident) {
        const nowMs = Date.now();
        const createdIncident = {
          ...res.incident,
          latitude: lat,
          longitude: lon,
          parsedStart: nowMs,
          parsedResolved: null,
          status: "open",
          isResolved: false,
          isActiveAtTime: true,
          stableKey: `live-${res.incident.id || nowMs}`,
        };

        setAllIncidents((prev) => [createdIncident, ...prev]);
        setSelectedName(createdIncident.id);
        setSelectedTarget({ lat, lon });
        setForm(defaultForm);
        setFormOpen(false);
        setSubmittingForm(false);
        setStatus("Incident active. Planning diversion and deployment...");

        runPlanResponse(createdIncident).catch((err) => {
          setError(`Could not plan response: ${err.message}`);
          setStatus("");
        });
      } else {
        throw new Error(res.message || "Failed to persist incident.");
      }
    } catch (err) {
      setError(`Could not add incident: ${err.message}`);
      setStatus("");
      setSubmittingForm(false);
    }
  }

  async function handleGeneratePatrolRoute() {
    if (!selectedTarget || !activeIncidents.length) return;
    setIsGeneratingPatrol(true);
    setPatrolRouteResult(null);

    const startLat = Number(selectedTarget.latitude || selectedTarget.lat);
    const startLon = Number(selectedTarget.longitude || selectedTarget.lon);

    const clusterIncidents = localClusterFor(startLat, startLon);

    if (clusterIncidents.length < 2) {
      setError("At least 2 active incidents required in this radius to generate a patrol route.");
      setIsGeneratingPatrol(false);
      return;
    }

    const startPoint = {
      incident_id: String(selectedTarget.id || selectedTarget.incident_id || "start-node"),
      lat: startLat,
      lon: startLon,
    };

    const otherPoints = clusterIncidents
      .filter((i) => {
        const iLat = Number(i.latitude || i.lat);
        const iLon = Number(i.longitude || i.lon);
        return Math.abs(iLat - startLat) > 1e-5 || Math.abs(iLon - startLon) > 1e-5;
      })
      .map((i) => ({
        incident_id: String(i.id || i.incident_id || "node"),
        lat: Number(i.latitude || i.lat),
        lon: Number(i.longitude || i.lon),
      }));

    const activeCluster = [startPoint, ...otherPoints];

    try {
      const res = await optimizePatrolRoute({
        start_point: startPoint,
        active_cluster: activeCluster,
      });

      if (res.status === "error") {
        setError(`Could not build patrol route: ${res.message}`);
      } else {
        setPatrolRouteResult(res);
      }
    } catch (err) {
      setError(`Patrol route error: ${err.message}`);
    } finally {
      setIsGeneratingPatrol(false);
    }
  }

  function handleClearAll() {
    setResponsePlan(null);
    setClusterCount(0);
    setPatrolRouteResult(null);
    setSimilarEventsResult(null);
    setRouteResult(null);
    setRouteStart(null);
    setRouteEnd(null);
    setSelectedTarget(null);
    setSelectedName("");
    clearRoute();
  }

  function toggleRouteMode() {
    clearRoute();
    setRouteMode(true);
    setRouteStatus("Click where the trip starts.");
  }

  function clearRoute() {
    setRouteMode(false);
    setRouteStart(null);
    setRouteEnd(null);
    setRouteResult(null);
    setRouteCalculating(false);
    setRouteStatus(ROUTE_HINT);
  }

  async function handleRoutePlanClick(latlng) {
    if (!routeMode) return;

    if (!routeStart) {
      setRouteStart({ lat: latlng.lat, lon: latlng.lng });
      setRouteStatus("Start set (A). Now click where the trip ends.");
    } else if (!routeEnd) {
      const end = { lat: latlng.lat, lon: latlng.lng };
      setRouteEnd(end);
      setRouteMode(false);

      setRouteCalculating(true);
      setRouteStatus("Finding a route around the active incidents...");

      const blocking = getBlockingIncidents(routeStart, end);
      const blockingPayload = blocking.map((inc) => ({
        lat: Number(inc.latitude),
        lon: Number(inc.longitude),
      }));

      try {
        const data = await calculateRouteDiversion({
          start: routeStart,
          end,
          blocking_incidents: blockingPayload,
        });
        setRouteResult({ ...data, blockingCount: blockingPayload.length });

        if (data.status === "success") {
          setRouteStatus(
            blockingPayload.length
              ? `Route found. It goes around ${blockingPayload.length} active incident${blockingPayload.length === 1 ? "" : "s"}.`
              : "Route found. No active incidents on the way.",
          );
        } else if (data.status === "gridlock") {
          setRouteStatus("No way through: every route between these points is blocked by an incident.");
        } else {
          setRouteStatus(data.message || "Could not find a route.");
        }
      } catch (err) {
        setRouteResult({ status: "error", message: err.message });
        setRouteStatus(`Could not find a route: ${err.message}`);
      } finally {
        setRouteCalculating(false);
      }
    }
  }

  return (
    <div className="flex h-screen w-screen flex-col bg-[#f8fafc] text-[#0f172a] overflow-hidden antialiased font-sans">
      <header className="h-16 px-6 bg-white border-b border-slate-200 flex items-center justify-between shrink-0 shadow-sm z-20">
        <div className="flex items-center gap-2">
          <h1 className="text-base font-extrabold tracking-tight text-slate-900">
            ReRoutz <span className="text-emerald-600 font-mono">AI</span>
          </h1>
          <span className="text-[10px] uppercase font-bold tracking-wider px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
            Bengaluru City
          </span>
        </div>

        <nav className="flex items-center p-1 rounded-xl bg-slate-100 border border-slate-200">
          {[
            { id: "map", label: "Operations Map" },
            { id: "analytics", label: "Analytics Dashboard" },
          ].map((tab) => (
            <button
              key={tab.id}
              onClick={() => setCurrentView(tab.id)}
              className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition-all ${
                currentView === tab.id
                  ? "bg-white text-emerald-700 shadow-sm border border-slate-200/80"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="flex items-center gap-3">
          {trafficMode && (
            <span
              className={`text-[10px] font-bold uppercase px-2 py-1 rounded-lg border ${
                trafficMode === "live"
                  ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                  : "bg-amber-50 text-amber-700 border-amber-200"
              }`}
              title="Live: TomTom readings. Estimated: worked out from the time of day and the type of road."
            >
              Traffic: {trafficMode === "live" ? "live" : "estimated"}
            </span>
          )}
          <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-slate-50 border border-slate-200 text-xs">
            <span
              className={`h-2 w-2 rounded-full ${liveConnected ? "bg-emerald-500 animate-pulse" : "bg-slate-300"}`}
              title={liveConnected ? "Live updates connected" : "Live updates offline, refreshing every minute"}
            ></span>
            <span className="text-slate-500 font-medium">Active Incidents:</span>
            <span className="font-mono font-bold text-slate-900">{activeIncidents.length}</span>
          </div>
          {error && (
            <span className="text-xs font-medium text-rose-600 bg-rose-50 px-3 py-1.5 rounded-xl border border-rose-200 truncate max-w-xs">
              {error}
            </span>
          )}
        </div>
      </header>

      {currentView === "analytics" ? (
        <main className="flex-1 w-full bg-[#f8fafc] overflow-hidden p-6">
          <AnalyticsPanel />
        </main>
      ) : (
        <div className="flex flex-1 min-h-0 w-full overflow-hidden">
          <aside className="w-80 bg-white border-r border-slate-200 shrink-0 flex flex-col z-10">
            <div className="flex-1 overflow-y-auto custom-scrollbar p-4 space-y-4">
              <TimelineScrubber
                minTime={minTime}
                maxTime={maxTime}
                value={selectedTime}
                disabled={!allIncidents.length}
                onChange={(value) => {
                  const clamped = Math.max(minTime, Math.min(value, maxTime));
                  setSelectedTime(clamped);
                  handleClearAll();
                }}
              />

              <RadiusSlider value={radiusKm} onChange={setRadiusKm} />

              <label className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                <span>
                  <span className="block font-bold text-slate-800">Show traffic</span>
                  <span className="text-[10px] text-slate-500">
                    Colours main roads green to red by how busy they are, within 1.5 km of the selected incident
                    (updates every minute)
                  </span>
                </span>
                <input type="checkbox" checked={showTraffic} onChange={(e) => setShowTraffic(e.target.checked)} />
              </label>

              <RoutePlannerPanel
                routeMode={routeMode}
                routeStart={routeStart}
                routeEnd={routeEnd}
                routeStatus={routeStatus}
                calculating={routeCalculating}
                onToggle={toggleRouteMode}
                onClear={clearRoute}
              />

              <IncidentForm
                open={formOpen}
                onToggle={() => setFormOpen((value) => !value)}
                form={form}
                onChange={handleFormChange}
                onSubmit={handleFormSubmit}
                mapPoint={form.lat && form.lon ? { lat: Number(form.lat), lon: Number(form.lon) } : null}
                submitting={submittingForm}
              />
            </div>
          </aside>

          <main className="relative flex-1 min-w-0 h-full bg-slate-100">
            {status && (
              <div className="absolute top-4 left-4 z-[400] bg-white/95 backdrop-blur px-3.5 py-2 rounded-xl border border-slate-200 shadow-sm text-xs text-slate-700 flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-amber-500 animate-ping"></span>
                <span>{status}</span>
              </div>
            )}

            <MapView
              incidents={mapIncidents}
              selectedTarget={selectedTarget}
              radiusKm={radiusKm}
              formOpen={formOpen}
              onMapClick={handleMapClick}
              onFindSimilarEvents={handleFindSimilarEvents}
              onResolveIncident={handleResolveIncident}
              routeMode={routeMode}
              routeStart={routeStart}
              routeEnd={routeEnd}
              routeResult={routeResult}
              patrolRouteResult={patrolRouteResult}
              onRoutePlanClick={handleRoutePlanClick}
              onPlanResponse={handlePlanResponse}
              responsePlan={responsePlan}
              trafficRoads={trafficRoads}
            />
          </main>

          <aside className="w-96 bg-white border-l border-slate-200 shrink-0 flex flex-col z-10">
            <div className="flex-1 overflow-y-auto custom-scrollbar p-4 space-y-4">
              <ResponsePlanPanel plan={responsePlan} onClear={() => setResponsePlan(null)} />
              <DiversionResultsPanel
                status={status}
                selectedName={selectedName}
                clusterCount={clusterCount}
                similarEventsResult={similarEventsResult}
                patrolRouteResult={patrolRouteResult}
                isGeneratingPatrol={isGeneratingPatrol}
                onGeneratePatrolRoute={handleGeneratePatrolRoute}
                routeResult={routeResult}
                routeMode={routeMode}
                error={error}
                onClearAll={handleClearAll}
                onClearSimilarEvents={() => setSimilarEventsResult(null)}
                onClearPatrolRoute={() => setPatrolRouteResult(null)}
                onClearPointToPoint={clearRoute}
              />
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}