"""
Experiment E1: compare diversion strategies over many simulated incidents.

    python -m reroutz.sim.experiments --name silkboard --incidents 5 --seeds 3

For every (incident location, seed) pair, each strategy is run on identical
demand. Results go to reroutz/sim/output/<name>/results.csv and summary.md.

The summary compares every strategy with "naive" on the same incident and
seed (paired differences), which removes most of the noise that comes from
some incidents simply being worse than others.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from reroutz.graph.store import GraphStore

from .network import OUTPUT
from .runner import STRATEGIES, RunResult, Scenario, run
from .sumo_graph import graph_from_net

INCIDENT_ROADS = {"primary", "secondary", "tertiary", "trunk"}
METRICS = ("total_time_loss_veh_h", "max_queue_veh", "teleports", "mean_trip_duration_s")


def pick_incidents(store: GraphStore, n: int, seed: int, keep_within: float = 0.6,
                   min_gap_m: float = 400) -> List[Tuple[float, float]]:
    """Random midpoints of main roads, away from the area's edge and from each other."""
    lats = [d["y"] for _, d in store.G.nodes(data=True)]
    lons = [d["x"] for _, d in store.G.nodes(data=True)]
    clat, clon = sum(lats) / len(lats), sum(lons) / len(lons)
    radius = max(store.distance_m(clat, clon, la, lo) for la, lo in zip(lats, lons))

    candidates = []
    for u, v, d in store.G.edges(data=True):
        if d.get("highway") not in INCIDENT_ROADS or d.get("length", 0) < 60:
            continue
        (a, b), (c, e) = store.node_latlon(u), store.node_latlon(v)
        mid = ((a + c) / 2, (b + e) / 2)
        if store.distance_m(clat, clon, *mid) <= keep_within * radius:
            candidates.append(mid)

    random.Random(seed).shuffle(candidates)
    chosen: List[Tuple[float, float]] = []
    for p in candidates:
        if all(store.distance_m(*p, *q) >= min_gap_m for q in chosen):
            chosen.append(p)
        if len(chosen) == n:
            break
    return chosen


def mean_ci(values: Sequence[float]) -> Tuple[float, float]:
    """Mean and half-width of a 95% confidence interval (t distribution)."""
    vals = [v for v in values if v is not None and not math.isnan(v)]
    if not vals:
        return float("nan"), float("nan")
    m = sum(vals) / len(vals)
    if len(vals) < 2:
        return m, float("nan")
    from scipy import stats

    sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))
    return m, stats.t.ppf(0.975, len(vals) - 1) * sd / math.sqrt(len(vals))


def summarise(rows: List[dict], baseline: str = "naive") -> str:
    by_key: Dict[Tuple, Dict[str, dict]] = {}
    for r in rows:
        key = (round(r["incident_lat"], 6), round(r["incident_lon"], 6), r["seed"])
        by_key.setdefault(key, {})[r["strategy"]] = r
    strategies = [s for s in STRATEGIES if any(s in v for v in by_key.values())]

    lines = ["# Simulation results", "", f"{len(by_key)} incident/seed pairs.", ""]
    lines += ["## Averages (mean ± 95% CI)", "", "| Strategy | " + " | ".join(METRICS) + " |",
              "|---|" + "---|" * len(METRICS)]
    for s in strategies:
        cells = []
        for m in METRICS:
            mean, ci = mean_ci([v[s][m] for v in by_key.values() if s in v])
            cells.append(f"{mean:.1f} ± {ci:.1f}" if not math.isnan(ci) else f"{mean:.1f}")
        lines.append(f"| {s} | " + " | ".join(cells) + " |")

    lines += ["", f"## Paired change vs {baseline} (same incident and seed)", "",
              "Negative = less than " + baseline + ". Time loss is vehicle-hours over the whole run.", "",
              "| Strategy | Δ time loss (veh·h) | Δ time loss (%) | Δ max queue (veh) | runs better than naive |",
              "|---|---|---|---|---|"]
    for s in strategies:
        if s == baseline:
            continue
        pairs = [v for v in by_key.values() if s in v and baseline in v]
        if not pairs:
            continue
        d_loss = [v[s]["total_time_loss_veh_h"] - v[baseline]["total_time_loss_veh_h"] for v in pairs]
        d_pct = [100 * d / v[baseline]["total_time_loss_veh_h"]
                 for d, v in zip(d_loss, pairs) if v[baseline]["total_time_loss_veh_h"] > 0]
        d_queue = [v[s]["max_queue_veh"] - v[baseline]["max_queue_veh"] for v in pairs]
        wins = sum(d < 0 for d in d_loss)
        (ml, cl), (mp, cp), (mq, cq) = mean_ci(d_loss), mean_ci(d_pct), mean_ci(d_queue)
        lines.append(f"| {s} | {ml:+.1f} ± {cl:.1f} | {mp:+.1f}% ± {cp:.1f} | {mq:+.1f} ± {cq:.1f} | {wins}/{len(pairs)} |")
    fallbacks = [r["reroute_fallbacks"] for r in rows if r["strategy"] == "reroutz"]
    handled = [r["vehicles_handled"] for r in rows if r["strategy"] == "reroutz"]
    if handled and sum(handled):
        lines += ["", f"ReRoutz route fallbacks (SUMO rejected the spliced route): "
                      f"{sum(fallbacks)} of {sum(handled)} handled vehicles "
                      f"({100 * sum(fallbacks) / sum(handled):.1f}%)."]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--incidents", type=int, default=5)
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--strategies", default=",".join(STRATEGIES))
    ap.add_argument("--start", type=int, default=900)
    ap.add_argument("--duration", type=int, default=1800)
    ap.add_argument("--end", type=int, default=3600)
    ap.add_argument("--pick-seed", type=int, default=7, help="seed for choosing incident locations")
    args = ap.parse_args()

    import sumolib

    folder = OUTPUT / args.name
    net, routes = folder / "area.net.xml", folder / "demand.rou.xml"
    for f in (net, routes):
        if not f.is_file():
            raise SystemExit(f"{f} missing: run reroutz.sim.network and reroutz.sim.demand first")

    store = GraphStore(graph_from_net(sumolib.net.readNet(str(net))))
    incidents = pick_incidents(store, args.incidents, args.pick_seed)
    (folder / "incidents.json").write_text(json.dumps(incidents, indent=2))
    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]

    rows: List[dict] = []
    total = len(incidents) * args.seeds * len(strategies)
    done = 0
    for i, inc in enumerate(incidents):
        for seed in range(1, args.seeds + 1):
            for s in strategies:
                sc = Scenario(net=net, routes=routes, incident=inc, strategy=s, seed=seed,
                              start_s=args.start, duration_s=args.duration, end_s=args.end,
                              out_dir=folder / "runs" / f"inc{i}_seed{seed}_{s}")
                res: RunResult = run(sc, store)
                rows.append(res.to_row())
                done += 1
                print(f"[{done}/{total}] incident {i} seed {seed} {s:<9} "
                      f"time loss {res.total_time_loss_veh_h:8.1f} veh·h  max queue {res.max_queue_veh}")

    with (folder / "results.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    summary = summarise(rows)
    (folder / "summary.md").write_text(summary, encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
