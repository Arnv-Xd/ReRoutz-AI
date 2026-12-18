import { Fragment } from "react";

export const detourColors = ["#2563eb", "#7c3aed", "#0891b2", "#c026d3", "#0d9488"];
export const upstreamColors = ["#ea580c", "#d97706", "#b45309"];

const POST_NAMES = {
  incident: "Incident site",
  diversion_start: "Diversion point",
  upstream_split: "Early diversion point",
  turn: "Turn",
  sign: "Sign",
};

// "incident + diversion_start" -> "Incident site + diversion point"
export function postName(kind) {
  const parts = kind.split(" + ").map((k) => POST_NAMES[k] || k.replaceAll("_", " "));
  return parts.map((p, i) => (i ? p.toLowerCase() : p)).join(" + ");
}

// vehicles an hour, rounded the way people say them
function vehicles(vph) {
  const step = vph < 1000 ? 10 : 50;
  return (Math.round(vph / step) * step).toLocaleString("en-IN");
}

function duration(minutes) {
  if (minutes == null) return "–";
  if (minutes >= 10080) return "a week or more";
  if (minutes >= 120) return `${(minutes / 60).toFixed(1)} h`;
  return `${Math.round(minutes)} min`;
}

function plural(n, word) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function Stat({ label, value, sub }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50 p-2">
      <div className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-sm font-bold text-slate-900">{value}</div>
      {sub && <div className="text-[10px] text-slate-500">{sub}</div>}
    </div>
  );
}

function Section({ title, children }) {
  return (
    <div className="space-y-1">
      <h4 className="text-[11px] font-bold uppercase tracking-wide text-slate-700">{title}</h4>
      {children}
    </div>
  );
}

// all roads up to five; two detours often share their first three roads
function routeText(roads = []) {
  if (!roads.length) return "local streets";
  return roads.length > 5 ? `${roads.slice(0, 5).join(" → ")} → …` : roads.join(" → ");
}

// "Ali Asker Road, Ali Asker Road" -> "Ali Asker Road (2)"
function countedNames(names) {
  const counts = new Map();
  names.forEach((n) => counts.set(n, (counts.get(n) || 0) + 1));
  return [...counts].map(([n, c]) => (c > 1 ? `${n} (${c})` : n)).join(", ");
}

function RouteRow({ x, label, colour }) {
  return (
    <div className="rounded-lg border border-slate-100 p-1.5">
      <div className="flex items-center justify-between text-[11px]">
        <span className="flex items-center gap-1.5 font-semibold text-slate-700">
          <span className="inline-block h-2 w-2 rounded-full" style={{ background: colour }} />
          {label}
        </span>
        <span className="text-slate-700">
          about <strong>{vehicles(x.flow_vph)}</strong> vehicles/hour
        </span>
      </div>
      <div className="my-1 h-1.5 w-full rounded bg-slate-100">
        <div className="h-1.5 rounded" style={{ width: `${x.share * 100}%`, background: colour }} />
      </div>
      <div className="text-[10px] text-slate-500">
        {routeText(x.roads)} · {(x.length_m / 1000).toFixed(1)} km · about {duration(x.loaded_time_s / 60)}
        {x.max_vc > 1 && <span className="ml-1 rounded bg-amber-100 px-1 text-amber-800">busy roads</span>}
      </div>
    </div>
  );
}

function TrafficSplit({ d, partial }) {
  const parts = [];
  if (partial) parts.push(`${vehicles(d.passing_vph)} still get past`);
  if (d.diverted_locally_vph > 0) parts.push(`${vehicles(d.diverted_locally_vph)} take the detours below`);
  if (d.diverted_upstream_vph > 0) parts.push(`${vehicles(d.diverted_upstream_vph)} are sent off earlier`);
  if (d.unplaced_vph > 0) parts.push(`${vehicles(d.unplaced_vph)} will queue`);
  return (
    <p className="text-[10px] text-slate-500">
      About {vehicles(d.demand_vph)} vehicles an hour use this road: {parts.join(", ")}.
    </p>
  );
}

function Post({ p }) {
  return (
    <div className="rounded-lg border border-slate-100 p-1.5 text-[11px]">
      <div className="flex justify-between font-semibold text-slate-800">
        <span>{postName(p.kind)}</span>
        <span>
          {plural(p.officers, "officer")}
          {p.barricades ? ` · ${plural(p.barricades, "barricade")}` : ""}
          {p.signs ? ` · ${plural(p.signs, "sign")}` : ""}
        </span>
      </div>
      <ul className="ml-3 list-disc text-[10px] text-slate-500">
        {p.reasons.map((r, k) => (
          <li key={k}>{r}</li>
        ))}
      </ul>
      {p.sent_from.length > 0 && (
        <div className="mt-0.5 text-[10px] text-blue-700">
          Send:{" "}
          {p.sent_from.map((s, k) => (
            <Fragment key={s.station}>
              {k > 0 && ", "}
              {s.officers} from {s.station} (arrive in ~{Math.max(1, Math.round(s.eta_min))} min)
            </Fragment>
          ))}
        </div>
      )}
    </div>
  );
}

function Impact({ impact, relief }) {
  const hours = impact.expected_blocked_hours;
  const lines = [`about ${impact.vehicles_rerouted.toLocaleString("en-IN")} vehicles rerouted`];
  if (impact.vehicles_with_no_route > 0) {
    lines.push(`about ${impact.vehicles_with_no_route.toLocaleString("en-IN")} caught in the queue`);
  }
  lines.push(`${Math.round(impact.officer_hours)} officer-hours`);
  if (relief > 0) lines.push(`a relief shift for ${relief} officers`);
  return (
    <div className="rounded-lg border border-indigo-100 bg-indigo-50/60 p-2 text-[11px] text-indigo-900">
      <strong className="block">
        {hours >= impact.horizon_hours - 3
          ? `Over the next ${impact.horizon_hours} hours (road blocked for about ${hours.toFixed(1)} h of them)`
          : `Over the whole incident (road blocked about ${hours < 1 ? `${Math.round(hours * 60)} min` : `${hours.toFixed(1)} h`} on average)`}
      </strong>
      <div className="text-[10px] text-indigo-800">{lines.join(" · ")}</div>
    </div>
  );
}

// within half a vehicle-hour of each other: no real choice between strategies
function sameResult(c) {
  const v = [c.reroutz, c.naive_shortest_path, c.uncoordinated_drivers].map((r) => r.added_vehicle_hours);
  return Math.max(...v) - Math.min(...v) < 0.5;
}

function Comparison({ comparison }) {
  const rows = [
    ["ReRoutz plan", comparison.reroutz],
    ["Everyone on the shortest detour", comparison.naive_shortest_path],
    ["Drivers choose for themselves", comparison.uncoordinated_drivers],
  ];
  return (
    <table className="w-full text-[10px]">
      <thead>
        <tr className="text-left text-slate-500">
          <th className="py-0.5 font-semibold">Plan</th>
          <th className="py-0.5 text-right font-semibold">Extra delay (veh·h per hour)</th>
          <th className="py-0.5 text-right font-semibold">Roads overloaded</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([name, r], i) => (
          <tr key={name} className={i === 0 ? "font-bold text-slate-900" : "text-slate-600"}>
            <td className="py-0.5">{name}</td>
            <td className="py-0.5 text-right font-mono">{r.added_vehicle_hours.toFixed(1)}</td>
            <td className="py-0.5 text-right font-mono">{r.roads_over_limit}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Details({ diversion, clearance, deployment, impact }) {
  const c = diversion.comparison;
  return (
    <details className="rounded-lg border border-slate-100 p-1.5 text-[10px] text-slate-600">
      <summary className="cursor-pointer font-semibold text-slate-700">Why this plan (details)</summary>
      <div className="mt-1 space-y-1.5">
        {c &&
          (sameResult(c) ? (
            <p>
              All three strategies give the same extra delay here ({c.reroutz.added_vehicle_hours.toFixed(1)} veh·h per
              hour): only one detour has spare room, so there is no split to optimise.
            </p>
          ) : (
            <Comparison comparison={c} />
          ))}
        {c && (
          <p>
            Compared on the nearby detours only, for the traffic they can take. A road counts as overloaded above 1.2× its
            capacity. The ReRoutz split is the system optimum (Frank–Wolfe); "drivers choose for themselves" is the user
            equilibrium.
          </p>
        )}
        {clearance && (
          <p>
            Clearance:{" "}
            {clearance.median_minutes == null
              ? "most similar incidents were still open a week later"
              : `half of similar incidents clear within ${duration(clearance.median_minutes)}, 90% within ${
                  clearance.p90_minutes == null ? "more than a week" : duration(clearance.p90_minutes)
                }`}{" "}
            (survival model on past Bengaluru incidents)
            {clearance.elapsed_minutes > 0 && `, counted from now; this one has been open ${duration(clearance.elapsed_minutes)}`}.
            Each post's chance comes from the same model.
          </p>
        )}
        {impact && (
          <p>
            The average blocked time is higher than the median because a few incidents like this last for hours. It counts
            the next {impact.horizon_hours} h only and assumes {impact.assumption}.
          </p>
        )}
        <p>
          Officers: about one per 700 vehicles an hour at each post; a turn gets an officer only where drivers change
          road and at least 200 vehicles an hour turn (300 after a route's first turn), quieter turns get a sign. Officers come from the station responsible for the area first, and it covers the
          incident site and diversion points before turns; other stations only help when it runs short, and each
          post gets one station's team where possible. Station
          positions are approximate (centre of each station's area).
        </p>
        <p>
          Traffic: {diversion.traffic_source}. Worked out in {diversion.compute_ms} ms
          {deployment?.dispatch?.mean_eta_min != null && `; average officer travel ${deployment.dispatch.mean_eta_min} min`}.
        </p>
      </div>
    </details>
  );
}

export default function ResponsePlanPanel({ plan, onClear }) {
  if (!plan) return null;
  const { diversion, clearance, deployment, impact } = plan;

  if (diversion?.status !== "success") {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
        <strong className="block">No way around this road</strong>
        {diversion?.message || "Every way around this point is also blocked."}
      </div>
    );
  }

  const partial = diversion.closure === "partial";
  const live = diversion.traffic_source === "live";
  const saved = diversion.comparison?.vehicle_hours_saved_vs_naive ?? 0;
  const points = deployment?.control_points ?? [];
  const staffed = points.filter((p) => p.kind !== "sign");
  const signPosts = points.filter((p) => p.kind === "sign");
  // the queue warning is already in the amber box; station positions live in the details
  const headsUp = (deployment?.notes ?? []).filter((n) => !n.includes("no free route") && !n.startsWith("Station"));
  let colour = 0;
  let upColour = 0;

  return (
    <div className="space-y-3 rounded-xl border border-blue-200 bg-white p-3 shadow-sm">
      <div className="flex items-center justify-between">
        <div>
          <h3 className="text-xs font-bold uppercase tracking-wider text-blue-800">Response plan</h3>
          <p className="text-[10px] text-slate-500">
            {partial ? "One lane blocked" : "Road closed"} · {live ? "live traffic" : "estimated traffic (no live feed)"}
          </p>
        </div>
        <button onClick={onClear} className="rounded-lg border border-slate-200 px-2 py-0.5 text-[10px] font-semibold text-slate-500 hover:bg-slate-100">
          Clear
        </button>
      </div>

      <div className="grid grid-cols-3 gap-1.5">
        <Stat
          label="Likely clear in"
          value={!clearance ? "–" : clearance.median_minutes == null ? "days" : `~${duration(clearance.median_minutes)}`}
          sub={
            !clearance
              ? "prediction unavailable"
              : clearance.median_minutes == null
                ? "incidents like this often stay open for days"
                : clearance.p90_minutes == null
                  ? "a few stay open for days"
                  : `could take up to ${duration(clearance.p90_minutes)}`
          }
        />
        <Stat label="Officers" value={deployment?.total_officers ?? "–"} sub={`at ${plural(staffed.length, "place")}`} />
        <Stat
          label="Barricades"
          value={deployment?.total_barricades ?? "–"}
          sub={deployment?.total_signs ? `+ ${plural(deployment.total_signs, "sign")}` : null}
        />
      </div>

      {!diversion.diversion_needed && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-2 text-[11px] text-emerald-800">
          <strong className="block">No diversion needed</strong>
          {diversion.message} Keep traffic moving past the blocked lane.
        </div>
      )}

      {diversion.capacity_note && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-800">
          <strong className="block">Not all traffic can be rerouted</strong>
          {diversion.capacity_note}
        </div>
      )}

      {headsUp.length > 0 && (
        <ul className="ml-4 list-disc text-[11px] text-amber-800">
          {headsUp.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}

      {deployment?.status === "success" && (
        <Section title="Who goes where">
          {deployment.dispatch?.lead_station && deployment.dispatch.lead_officers > 0 && (
            <p className="text-[11px] text-slate-700">
              Led by <strong>{deployment.dispatch.lead_station}</strong> ({plural(deployment.dispatch.lead_officers, "officer")}),
              the station for this area
              {deployment.dispatch.support_stations?.length > 0 &&
                `; help from ${deployment.dispatch.support_stations
                  .map((s) => `${s.station} (${s.officers})`)
                  .join(", ")} because it doesn't have enough free officers`}
              .
            </p>
          )}
          {staffed.map((p, i) => (
            <Post key={i} p={p} />
          ))}
          {signPosts.length > 0 && (
            <div className="rounded-lg border border-slate-100 p-1.5 text-[11px]">
              <div className="flex justify-between font-semibold text-slate-800">
                <span>Signs at quieter turns</span>
                <span>{plural(signPosts.length, "sign")}</span>
              </div>
              <p className="text-[10px] text-slate-500">
                Too few vehicles for an officer, a sign is enough: onto{" "}
                {countedNames(signPosts.map((p) => p.reasons[0].split(" onto ")[1]))}
              </p>
            </div>
          )}
          {deployment.skipped_points?.length > 0 && (
            <div className="rounded-lg border border-dashed border-slate-200 p-1.5 text-[11px] text-slate-500">
              <div className="font-semibold">Not sent</div>
              {deployment.skipped_points.map((p, i) => (
                <div key={i} className="text-[10px]">
                  {postName(p.kind)} ({plural(p.officers, "officer")}):{" "}
                  {p.reasons[p.reasons.length - 1].replace(/^Skipped: /, "")}
                </div>
              ))}
            </div>
          )}
        </Section>
      )}

      {diversion.diversion_needed && (
        <Section title="Routes for diverted traffic">
          {saved > 0.05 && !sameResult(diversion.comparison) && (
            <p className="text-[11px] text-emerald-700">
              This split saves drivers about {Math.round(saved)} hours of travel time every hour, compared with sending
              everyone down the shortest detour.
            </p>
          )}
          {diversion.directions.map((d) => (
            <div key={d.closed_edge.join("-")} className="space-y-1">
              <div className="text-[11px] font-semibold text-slate-800">Traffic on {d.closed_road}</div>
              <TrafficSplit d={d} partial={partial} />
              {d.to_divert_vph > 0 && d.detours.length === 0 && (
                <p className="text-[11px] text-rose-600">No nearby detour for this direction.</p>
              )}
              {d.detours.map((x, j) => {
                // colours follow the map, which numbers every detour, used or not
                const c = detourColors[colour++ % detourColors.length];
                return x.flow_vph >= 1 ? <RouteRow key={j} x={x} label={`Detour ${j + 1}`} colour={c} /> : null;
              })}
              {d.upstream && (
                <div className="space-y-1 rounded-lg border border-orange-200 bg-orange-50/50 p-1.5">
                  <div className="text-[11px] font-semibold text-orange-800">
                    Early diversion: on {d.upstream.arriving_on}, {(d.upstream.distance_before_m / 1000).toFixed(1)} km
                    before the incident
                  </div>
                  {d.upstream.detours.map((x, j) => {
                    const c = upstreamColors[upColour++ % upstreamColors.length];
                    return x.flow_vph >= 1 ? <RouteRow key={j} x={x} label={`Early route ${j + 1}`} colour={c} /> : null;
                  })}
                </div>
              )}
            </div>
          ))}
        </Section>
      )}

      {impact && <Impact impact={impact} relief={deployment?.relief_officers} />}

      <Details diversion={diversion} clearance={clearance} deployment={deployment} impact={impact} />
    </div>
  );
}
