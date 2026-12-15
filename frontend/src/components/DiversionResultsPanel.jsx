import React from "react";

function clearTime(minutes) {
  if (minutes == null) return "Clear time not recorded";
  if (minutes < 60) return `Cleared in ${Math.max(1, Math.round(minutes))} min`;
  if (minutes < 48 * 60) return `Cleared in ${(minutes / 60).toFixed(1)} h`;
  return `Cleared after ${Math.round(minutes / 1440)} days`;
}

// visiting several incidents in one round: only worth it when there are at least two nearby
function PatrolCard({ count, result, busy, onGenerate, onClear }) {
  if (count < 2 && !result) return null;
  return (
    <section className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-2">
      <div className="flex items-center justify-between">
        <h3 className="text-xs font-bold uppercase tracking-wider text-slate-900">Patrol route</h3>
        {result && onClear && (
          <button onClick={onClear} className="text-slate-400 hover:text-slate-700 text-xs">✕</button>
        )}
      </div>
      <p className="text-[11px] text-slate-500">
        {count} active incidents nearby. One officer can visit them all in the shortest round trip.
      </p>
      {!result && (
        <button
          onClick={onGenerate}
          disabled={busy}
          className="w-full py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-bold transition disabled:opacity-50"
        >
          {busy ? "Finding the shortest round..." : "Plan patrol route"}
        </button>
      )}
      {result?.status === "success" && (
        <div className="flex justify-between rounded-lg border border-emerald-200 bg-emerald-50 p-2 text-xs text-emerald-900">
          <span>{(result.total_distance_m / 1000).toFixed(1)} km</span>
          <span>about {Math.ceil(result.total_travel_time_s / 60)} min of driving</span>
        </div>
      )}
    </section>
  );
}

export default function DiversionResultsPanel({
  status,
  selectedName,
  clusterCount,
  similarEventsResult,
  routeResult,
  patrolRouteResult,
  isGeneratingPatrol,
  onGeneratePatrolRoute,
  error,
  onClearAll,
  onClearSimilarEvents,
  onClearPatrolRoute,
  onClearPointToPoint,
}) {
  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex items-center justify-between border-b border-slate-100 pb-3">
        <div>
          <h2 className="text-xs font-bold uppercase tracking-wider text-slate-900">Incident Details</h2>
          <p className="text-[11px] text-slate-500 truncate max-w-[240px]">
            {selectedName || "Click any incident on the map"}
          </p>
        </div>
        <button
          onClick={onClearAll}
          className="px-2.5 py-1 rounded-lg text-xs font-semibold text-slate-500 hover:text-slate-800 hover:bg-slate-100 transition border border-slate-200"
        >
          Clear All
        </button>
      </div>

      {/* Status */}
      {status && (
        <div className="bg-amber-50/70 border border-amber-200 rounded-xl p-3 flex items-center gap-2.5 text-xs text-amber-800">
          <span className="h-2 w-2 rounded-full bg-amber-500 animate-ping shrink-0"></span>
          <span className="leading-snug">{status}</span>
        </div>
      )}

      {/* Error */}
      {error && (
        <div className="bg-rose-50 border border-rose-200 rounded-xl p-3 text-xs text-rose-700">
          <strong className="block font-bold mb-0.5">Notice</strong>
          {error}
        </div>
      )}

      <PatrolCard
        count={clusterCount}
        result={patrolRouteResult}
        busy={isGeneratingPatrol}
        onGenerate={onGeneratePatrolRoute}
        onClear={onClearPatrolRoute}
      />

      {/* Point-to-Point Route Result */}
      {routeResult && (
        <section className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-2.5">
          <div className="flex items-center justify-between border-b border-slate-100 pb-2">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-900">Route around incidents</h3>
            {onClearPointToPoint && (
              <button onClick={onClearPointToPoint} className="text-slate-400 hover:text-slate-700 text-xs">✕</button>
            )}
          </div>

          {routeResult.status === "success" ? (
            <div className="bg-emerald-50 border border-emerald-200 rounded-xl p-3 text-xs text-emerald-800">
              <span className="font-bold block">✓ Route found</span>
              <span className="text-[11px] text-emerald-700">
                {routeResult.blockingCount
                  ? `Goes around ${routeResult.blockingCount} active incident${routeResult.blockingCount === 1 ? "" : "s"}.`
                  : "No active incidents on the way."}
              </span>
            </div>
          ) : (
            <div className="bg-rose-50 border border-rose-200 rounded-xl p-3 text-xs text-rose-700">
              <span className="font-bold block">⚠ No way through</span>
              <span className="text-[11px]">Every route between these points is blocked by an incident.</span>
            </div>
          )}
        </section>
      )}

      {/* Similar Past Incidents */}
      {similarEventsResult?.matches && (
        <section className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
          <div className="flex items-center justify-between border-b border-slate-100 pb-2">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-900">Similar past incidents</h3>
            {onClearSimilarEvents && (
              <button onClick={onClearSimilarEvents} className="text-slate-400 hover:text-slate-700 text-xs">✕</button>
            )}
          </div>

          <p className="text-[11px] text-slate-500">The closest matches from past records, and how long each one really took.</p>
          <div className="space-y-2">
            {similarEventsResult.matches.map((match, idx) => (
              <div key={idx} className="p-2.5 rounded-xl bg-slate-50 border border-slate-200 text-xs space-y-1">
                <div className="flex justify-between items-start gap-2">
                  <span className="font-bold text-slate-800 capitalize">
                    {String(match.event_cause || match.event_type).replaceAll("_", " ")}
                  </span>
                  <span className="text-[10px] text-slate-500 shrink-0">{match.date}</span>
                </div>
                <p className="text-[11px] text-slate-500 line-clamp-2">{match.description}</p>
                <div className="flex justify-between border-t border-slate-200 pt-1 text-[10px] font-medium text-slate-600">
                  <span>{match.location}</span>
                  <span className={match.cleared_in_minutes == null ? "text-slate-400" : "text-emerald-700"}>
                    {clearTime(match.cleared_in_minutes)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}