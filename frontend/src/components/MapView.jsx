import { Circle, MapContainer, Marker, Polyline, Popup, TileLayer, useMap, useMapEvents } from "react-leaflet";
import L from "leaflet";
import { Fragment, useEffect } from "react";
import { detourColors, postName, upstreamColors } from "./ResponsePlanPanel.jsx";


const activeGreenIcon = L.divIcon({
  html: `<div style="width:20px;height:20px;background:#10b981;border:3px solid #ffffff;border-radius:50%;box-shadow:0 0 10px rgba(16,185,129,0.9), 0 2px 6px rgba(0,0,0,0.3);"></div>`,
  className: "",
  iconSize: [20, 20],
  iconAnchor: [10, 10],
});

const pastRedIcon = L.divIcon({
  html: `<div style="width:16px;height:16px;background:#e11d48;border:2px solid #ffffff;border-radius:50%;box-shadow:0 2px 6px rgba(0,0,0,0.3);"></div>`,
  className: "",
  iconSize: [16, 16],
  iconAnchor: [8, 8],
});


function makePointIcon(label, color) {
  return L.divIcon({
    html: `<div style="background:${color};color:white;width:28px;height:28px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:12px;border:2px solid white;box-shadow:0 3px 10px rgba(0,0,0,0.2);">${label}</div>`,
    className: "",
    iconSize: [28, 28],
    iconAnchor: [14, 14],
  });
}

function makePatrolStopIcon(number) {
  return L.divIcon({
    html: `<div style="background:#059669;color:white;width:22px;height:22px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-weight:900;font-size:11px;border:2px solid white;box-shadow:0 3px 8px rgba(5,150,105,0.4);">${number}</div>`,
    className: "",
    iconSize: [22, 22],
    iconAnchor: [11, 11],
  });
}

function postColor(kind) {
  if (kind.startsWith("incident")) return "#e11d48";
  if (kind.startsWith("diversion_start")) return "#1d4ed8";
  if (kind.startsWith("upstream")) return "#ea580c";
  if (kind === "sign") return "#94a3b8";
  return "#475569";
}

function makePostIcon(officers, kind) {
  const color = postColor(kind);
  if (kind === "sign") {
    return L.divIcon({
      html: `<div style="background:${color};color:white;width:14px;height:14px;border-radius:3px;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:9px;border:1.5px solid white;">S</div>`,
      className: "",
      iconSize: [14, 14],
      iconAnchor: [7, 7],
    });
  }
  return L.divIcon({
    html: `<div style="background:${color};color:white;min-width:22px;height:22px;padding:0 4px;border-radius:6px;display:flex;align-items:center;justify-content:center;font-weight:800;font-size:11px;border:2px solid white;box-shadow:0 2px 6px rgba(0,0,0,0.3);">${officers}</div>`,
    className: "",
    iconSize: [22, 22],
    iconAnchor: [11, 11],
  });
}

// green -> amber -> red as congestion goes from 0 to 1
function congestionColor(c) {
  if (c < 0.25) return "#16a34a";
  if (c < 0.5) return "#ca8a04";
  if (c < 0.75) return "#ea580c";
  return "#dc2626";
}

const pointAIcon = makePointIcon("A", "#059669");
const pointBIcon = makePointIcon("B", "#d97706");

function MapClickHandler({ enabled, onMapClick }) {
  useMapEvents({
    click(e) {
      if (enabled) {
        onMapClick({ lat: e.latlng.lat, lon: e.latlng.lng });
      }
    },
  });
  return null;
}

function RoutePlanClickHandler({ enabled, onRoutePlanClick }) {
  useMapEvents({
    click(e) {
      if (enabled) {
        onRoutePlanClick(e.latlng);
      }
    },
  });
  return null;
}

function CursorController({ routeMode }) {
  const map = useMap();
  useEffect(() => {
    const container = map.getContainer();
    container.style.cursor = routeMode ? "crosshair" : "";
    return () => { container.style.cursor = ""; };
  }, [map, routeMode]);
  return null;
}

// zoom to the selected incident and its radius while the plan is worked out
function FitTarget({ target, radiusKm }) {
  const map = useMap();
  useEffect(() => {
    if (!target || !Number.isFinite(target.lat) || !Number.isFinite(target.lon)) return;
    const bounds = L.latLng(target.lat, target.lon).toBounds(radiusKm * 1000);
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [50, 50], maxZoom: 15 });
  }, [map, target, radiusKm]);
  return null;
}

function FitPlan({ plan }) {
  const map = useMap();
  useEffect(() => {
    const diversion = plan?.diversion;
    if (diversion?.status !== "success") return;
    const group = L.featureGroup([L.marker([diversion.incident.lat, diversion.incident.lon])]);
    diversion.directions.forEach((d) => {
      d.detours.forEach((x) => group.addLayer(L.polyline(x.coordinates)));
      (d.upstream?.detours || []).forEach((x) => group.addLayer(L.polyline(x.coordinates)));
    });
    if (group.getBounds().isValid()) map.fitBounds(group.getBounds(), { padding: [60, 60], maxZoom: 16 });
  }, [map, plan]);
  return null;
}

function FitRoute({ routeStart, routeEnd, routeResult }) {
  const map = useMap();
  useEffect(() => {
    if (!routeStart || !routeEnd) return;
    if (routeResult?.status !== "success" || !Array.isArray(routeResult.coordinates)) return;
    const group = L.featureGroup([
      L.marker([routeStart.lat, routeStart.lon]),
      L.marker([routeEnd.lat, routeEnd.lon]),
      L.polyline(routeResult.coordinates),
    ]);
    if (group.getBounds().isValid()) {
      map.fitBounds(group.getBounds(), { padding: [50, 50], maxZoom: 15 });
    }
  }, [map, routeStart, routeEnd, routeResult]);
  return null;
}

function IncidentMarker({
  incident,
  lat,
  lon,
  onFindSimilarEvents,
  onResolveIncident,
  onPlanResponse,
}) {
  const map = useMap();
  function runAfterClosingPopup(action) {
    map.closePopup();
    window.requestAnimationFrame(() => action(incident));
  }

  // many records say "unknown" or nothing at all for the place: fall back to the cause
  const known = (v) => v && !["unknown", "nan", "none"].includes(String(v).trim().toLowerCase());
  const title = [incident.junction, incident.corridor, incident.zone, incident.address].find(known) || "Traffic incident";
  const cause = String(incident.event_cause || "Traffic Jam").replaceAll("_", " ");
  const isActive = incident.isActiveAtTime !== false && incident.status !== "resolved";

  return (
    <Marker position={[lat, lon]} icon={isActive ? activeGreenIcon : pastRedIcon} zIndexOffset={isActive ? 500 : 0}>
      <Popup>
        <div className="min-w-[220px] space-y-2.5 p-1">
          <div>
            <div className="flex items-center justify-between gap-1 mb-1">
              <span
                className={`text-[9px] font-bold uppercase px-1.5 py-0.5 rounded border ${
                  isActive
                    ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                    : "bg-rose-50 text-rose-700 border-rose-200"
                }`}
              >
                {isActive ? "● Active incident" : "Past / resolved"}
              </span>
              {incident.id && <span className="text-[9px] font-mono text-slate-400">{incident.id}</span>}
            </div>
            <h3 className="m-0 text-xs font-bold text-slate-900 capitalize leading-tight">{title}</h3>
            <span className="inline-block text-[10px] font-bold uppercase text-amber-700 bg-amber-50 px-1.5 py-0.5 rounded border border-amber-200 mt-1">
              {cause}
            </span>
          </div>

          {onPlanResponse && (
            <button
              type="button"
              onClick={() => runAfterClosingPopup(onPlanResponse)}
              className="w-full py-1.5 rounded-lg bg-blue-700 hover:bg-blue-600 text-white font-bold text-[10px] transition"
            >
              {isActive ? "Plan response" : "Replay: plan response"}
            </button>
          )}

          <button
            type="button"
            onClick={() => runAfterClosingPopup(onFindSimilarEvents)}
            className="w-full py-1.5 rounded-lg bg-slate-50 hover:bg-slate-100 text-slate-700 font-semibold text-[10px] transition border border-slate-200"
          >
            Similar past incidents
          </button>

          {isActive && onResolveIncident && (
            <button
              type="button"
              onClick={() => runAfterClosingPopup(onResolveIncident)}
              className="w-full py-1.5 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-800 font-bold text-[10px] transition border border-emerald-300"
            >
              ✓ Mark as resolved
            </button>
          )}
        </div>
      </Popup>
    </Marker>
  );
}

export default function MapView({
  incidents = [],
  selectedTarget,
  radiusKm,
  formOpen,
  onMapClick,
  onFindSimilarEvents,
  onResolveIncident,
  routeMode,
  routeStart,
  routeEnd,
  routeResult,
  patrolRouteResult,
  onRoutePlanClick,
  onPlanResponse,
  responsePlan,
  trafficRoads = [],
}) {
  return (
    <MapContainer center={[12.9716, 77.5946]} zoom={13} className="h-full w-full">
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
        url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
      />

      {trafficRoads.map((r, i) => (
        <Polyline
          key={`traffic-${i}`}
          positions={r.coordinates}
          pathOptions={{ color: congestionColor(r.congestion), weight: 4, opacity: 0.7 }}
        />
      ))}

      <MapClickHandler enabled={formOpen} onMapClick={onMapClick} />
      <RoutePlanClickHandler enabled={routeMode} onRoutePlanClick={onRoutePlanClick} />
      <CursorController routeMode={routeMode} />

      {incidents.map((incident) => {
        const lat = Number(incident.latitude ?? incident.lat);
        const lon = Number(incident.longitude ?? incident.lon);
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;

        return (
          <IncidentMarker
            key={`marker-${incident.id || incident.stableKey || `${lat}-${lon}`}`}
            incident={incident}
            lat={lat}
            lon={lon}
            onFindSimilarEvents={onFindSimilarEvents}
            onResolveIncident={onResolveIncident}
            onPlanResponse={onPlanResponse}
          />
        );
      })}

      {selectedTarget && Number.isFinite(Number(selectedTarget.lat)) && (
        <>
          <Marker
            position={[Number(selectedTarget.lat), Number(selectedTarget.lon)]}
            icon={activeGreenIcon}
            zIndexOffset={1000}
          />
          <Circle
            center={[Number(selectedTarget.lat), Number(selectedTarget.lon)]}
            radius={radiusKm * 1000}
            pathOptions={{ color: "#d97706", fillColor: "#d97706", fillOpacity: 0.08, dashArray: "5 5", weight: 2 }}
          />
        </>
      )}


      <FitTarget target={selectedTarget} radiusKm={radiusKm} />

      {routeStart && <Marker position={[routeStart.lat, routeStart.lon]} icon={pointAIcon} />}
      {routeEnd && <Marker position={[routeEnd.lat, routeEnd.lon]} icon={pointBIcon} />}

      {routeResult?.status === "success" && (
        <Polyline positions={routeResult.coordinates} pathOptions={{ color: "#059669", weight: 5, opacity: 0.95, lineJoin: "round" }} />
      )}

      {patrolRouteResult?.status === "success" && (
        <>
          <Polyline positions={patrolRouteResult.route_coordinates} pathOptions={{ color: "#059669", weight: 4, opacity: 0.8, dashArray: "8, 8", lineJoin: "round" }} />
          {patrolRouteResult.ordered_incident_ids.map((id, index) => {
            const incident = incidents.find((i) => i.id === id) || (selectedTarget?.id === id ? selectedTarget : null);
            if (!incident) return null;
            return (
              <Marker
                key={`patrol-stop-${id}-${index}`}
                position={[Number(incident.latitude ?? incident.lat), Number(incident.longitude ?? incident.lon)]}
                icon={makePatrolStopIcon(index )}
                zIndexOffset={1000}
              />
            );
          })}
        </>
      )}

      {responsePlan?.diversion?.directions?.map((d) =>
        d.closed_coordinates ? (
          <Polyline
            key={`closed-${d.closed_edge.join("-")}`}
            positions={d.closed_coordinates}
            pathOptions={{ color: "#dc2626", weight: 7, opacity: 0.9, dashArray: "6, 6", lineCap: "butt" }}
          >
            <Popup>
              <div className="text-xs">
                <strong>Blocked: {d.closed_road}</strong>
                <div>about {d.closed_length_m} m</div>
              </div>
            </Popup>
          </Polyline>
        ) : null,
      )}

      {responsePlan?.diversion?.status === "success" && (() => {
        let colour = 0;
        return responsePlan.diversion.directions.flatMap((d) =>
          d.detours.map((x, j) => {
            const c = detourColors[colour++ % detourColors.length];
            if (x.share <= 0) return null;
            return (
              <Fragment key={`plan-${d.closed_edge.join("-")}-${j}`}>
                <Polyline positions={x.coordinates} pathOptions={{ color: "#ffffff", weight: 4 + 10 * x.share, opacity: 0.9 }} />
                <Polyline
                  positions={x.coordinates}
                  pathOptions={{ color: c, weight: 2 + 8 * x.share, opacity: 0.9, lineCap: "round", lineJoin: "round" }}
                >
                  <Popup>
                    <div className="text-xs">
                      <strong>Detour for traffic from {d.closed_road}</strong>
                      <div>
                        about {Math.round(x.flow_vph / 10) * 10} vehicles an hour{x.max_vc > 1 ? " · roads already busy" : ""}
                      </div>
                    </div>
                  </Popup>
                </Polyline>
              </Fragment>
            );
          })
        );
      })()}

      {responsePlan?.diversion?.status === "success" && (() => {
        let colour = 0;
        return responsePlan.diversion.directions.flatMap((d) =>
          (d.upstream?.detours || []).map((x, j) => {
            const c = upstreamColors[colour++ % upstreamColors.length];
            if (x.flow_vph <= 0) return null;
            const weight = 2 + 8 * Math.min(1, x.flow_vph / Math.max(d.to_divert_vph, 1));
            return (
              <Polyline
                key={`up-${d.closed_edge.join("-")}-${j}`}
                positions={x.coordinates}
                pathOptions={{ color: c, weight, opacity: 0.85, dashArray: "10, 6", lineCap: "round", lineJoin: "round" }}
              >
                <Popup>
                  <div className="text-xs">
                    <strong>Early diversion route from {d.upstream.arriving_on}</strong>
                    <div>
                      about {Math.round(x.flow_vph / 10) * 10} vehicles an hour{x.max_vc > 1 ? " · roads already busy" : ""}
                    </div>
                  </div>
                </Popup>
              </Polyline>
            );
          })
        );
      })()}

      {responsePlan?.deployment?.status === "success" &&
        responsePlan.deployment.control_points.map((p, i) => (
          <Marker key={`post-${i}`} position={[p.lat, p.lon]} icon={makePostIcon(p.officers, p.kind)} zIndexOffset={1200}>
            <Popup>
              <div className="text-xs space-y-1">
                <strong>
                  {p.kind === "sign" ? "Sign" : `${postName(p.kind)}: ${p.officers} officer${p.officers === 1 ? "" : "s"}`}
                </strong>
                {p.reasons.map((r, k) => (
                  <div key={k} className="text-slate-600">{r}</div>
                ))}
              </div>
            </Popup>
          </Marker>
        ))}

      <FitPlan plan={responsePlan} />
      <FitRoute routeStart={routeStart} routeEnd={routeEnd} routeResult={routeResult} />
    </MapContainer>
  );
}