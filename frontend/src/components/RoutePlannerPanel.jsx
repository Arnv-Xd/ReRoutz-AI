import React from "react";

export default function RoutePlannerPanel({
  routeMode,
  routeStart,
  routeEnd,
  routeStatus,
  calculating,
  onToggle,
  onClear,
}) {
  function toggleLabel() {
    if (calculating) return "Finding a route...";
    if (routeMode && !routeStart) return "Click the start (A)";
    if (routeMode && routeStart && !routeEnd) return "Click the end (B)";
    return routeStart ? "New route" : "Pick two points";
  }

  const isActive = routeMode || calculating;

  return (
    <section className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-xs font-bold uppercase tracking-wider text-slate-900">Route around incidents</h2>
          <p className="text-[11px] text-slate-500">For an ambulance, VIP or patrol: the fastest way between two points that avoids active incidents</p>
        </div>
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          onClick={onToggle}
          disabled={calculating}
          className={`flex-1 py-2.5 px-3 rounded-xl text-xs font-bold transition flex items-center justify-center gap-2 shadow-sm disabled:opacity-50 ${
            isActive
              ? "bg-amber-600 hover:bg-amber-500 text-white"
              : "bg-emerald-600 hover:bg-emerald-500 text-white"
          }`}
        >
          {calculating && (
            <span className="h-3 w-3 border-2 border-white border-t-transparent rounded-full animate-spin"></span>
          )}
          {toggleLabel()}
        </button>

        <button
          type="button"
          onClick={onClear}
          disabled={calculating}
          className="py-2.5 px-3 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-semibold transition border border-slate-200 disabled:opacity-50"
        >
          Clear
        </button>
      </div>

      {routeStatus && (
        <div className="bg-slate-50 border border-slate-200 rounded-xl p-2.5 text-[11px] text-slate-600 leading-snug">
          {routeStatus}
        </div>
      )}
    </section>
  );
}