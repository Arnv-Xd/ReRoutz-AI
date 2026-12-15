// Set VITE_API_BASE_URL in frontend/.env (Docker builds pass "/api").
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

async function request(path, options = {}) {
  const url = `${API_BASE_URL}${path}`;

  const response = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });

  const text = await response.text();

  // If Vite or HTML server responded instead of FastAPI JSON:
  if (text.trim().startsWith("<")) {
    throw new Error(`Server returned HTML instead of JSON from ${url}. Check if FastAPI is running on ${API_BASE_URL}`);
  }

  if (!response.ok) {
    let errorDetail = `Request failed with status ${response.status}`;
    try {
      const errJson = JSON.parse(text);
      errorDetail = errJson.detail || errJson.message || errorDetail;
    } catch {
      if (text) errorDetail = text;
    }
    throw new Error(errorDetail);
  }

  return JSON.parse(text);
}

export function getDataset() {
  return request("/get-dataset");
}

export function createIncident(payload) {
  return request("/create-incident", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function resolveIncident(incidentId) {
  return request(`/resolve-incident/${encodeURIComponent(incidentId)}`, {
    method: "POST",
  });
}

export function calculateClusterDiversion(payload) {
  return request("/calculate-cluster-diversion", {
    method: "POST",
    body: JSON.stringify({
      target: payload.target,
      active_cluster: payload.active_cluster,
    }),
  });
}

export function calculateRouteDiversion(payload) {
  return request("/calculate-route-diversion", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function predictDeployment(payload) {
  return request("/predict-deployment", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function predictDeploymentCluster(payload) {
  return request("/predict-deployment-cluster", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getAnalyticsSummary(startDate, endDate) {
  const params = new URLSearchParams();
  if (startDate) params.append("start_date", String(startDate));
  if (endDate) params.append("end_date", String(endDate));
  return request(`/analytics-summary?${params.toString()}`);
}

export function findSimilarIncidents(payload) {
  return request("/similar-incidents", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function planEvent(payload) {
  return request("/plan-event", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function optimizePatrolRoute(payload) {
  return request("/optimize-patrol-route", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getAuditLogs({ eventType, limit = 50, offset = 0 } = {}) {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (eventType) params.append("event_type", eventType);
  return request(`/audit-logs?${params.toString()}`);
}

export function getAuditStats() {
  return request("/audit-logs/stats");
}

export function getHealth() {
  return request("/health");
}

export function planResponse(payload) {
  return request("/plan-response", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function predictClearance(payload) {
  return request("/predict-clearance", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getTrafficAround(lat, lon, radiusM = 1500) {
  const params = new URLSearchParams({ lat: String(lat), lon: String(lon), radius_m: String(radiusM) });
  return request(`/traffic/around?${params.toString()}`);
}

// Live updates from the backend. Calls onEvent(event) for every message and
// reconnects with a growing delay if the connection drops. Returns a function
// that closes the connection for good.
export function connectEvents(onEvent, onStatus = () => {}) {
  const base = API_BASE_URL.startsWith("http")
    ? API_BASE_URL.replace(/^http/, "ws")
    : `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}${API_BASE_URL}`;
  let socket = null;
  let retry = 1000;
  let stopped = false;

  function open() {
    socket = new WebSocket(`${base}/ws`);
    socket.onopen = () => {
      retry = 1000;
      onStatus(true);
    };
    socket.onmessage = (msg) => {
      try {
        onEvent(JSON.parse(msg.data));
      } catch {
        // ignore anything that isn't JSON
      }
    };
    socket.onclose = () => {
      onStatus(false);
      if (!stopped) {
        setTimeout(open, retry);
        retry = Math.min(retry * 2, 30000);
      }
    };
  }

  open();
  return () => {
    stopped = true;
    if (socket) socket.close();
  };
}
