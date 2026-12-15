"""
Traffic demand for the study area, and calibrating how much of it there is.

    python -m reroutz.sim.demand --name silkboard --end 3600 --calibrate --target-speed-ratio 0.55

Trips are random origin/destination pairs (SUMO's randomTrips.py) with more
of them starting and ending at the edge of the area (through traffic). The
amount is set by the period: one new vehicle every `period` seconds.

Calibration tries several periods and keeps the one whose simulated speeds
on main roads come closest to a target share of free-flow speed, e.g. 0.55
for an evening peak (TomTom readings from the live app are a good source for
this number). It is a rough fit, and the report should say so.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

from .network import OUTPUT
from .sumo_env import binary, tool

MAIN_ROADS = ("highway.primary", "highway.secondary", "highway.trunk")


def random_trips(net: Path, routes: Path, end: int, period: float, seed: int = 42,
                 fringe_factor: float = 5.0, min_distance: float = 500.0) -> Path:
    trips = routes.with_suffix(".trips.xml")
    cmd = [
        sys.executable, str(tool("randomTrips.py")),
        "-n", str(net),
        "-o", str(trips),
        "-r", str(routes),
        "-b", "0", "-e", str(end),
        "-p", str(period),
        "--fringe-factor", str(fringe_factor),
        "--min-distance", str(min_distance),
        "--seed", str(seed),
        "--validate",
    ]
    subprocess.run(cmd, check=True)
    return routes


def main_road_speed_ratio(net: Path, routes: Path, end: int, warmup: int) -> float:
    """Mean speed / speed limit on main roads after warm-up, vehicle-weighted."""
    import sumolib
    import traci

    limits = {
        e.getID(): e.getSpeed()
        for e in sumolib.net.readNet(str(net)).getEdges()
        if e.getType().startswith(MAIN_ROADS)
    }
    edges = list(limits)
    traci.start([binary("sumo"), "-n", str(net), "-r", str(routes), "--end", str(end),
                 "--no-step-log", "true", "--no-warnings", "true", "--time-to-teleport", "300"])
    try:
        num = den = 0.0
        while traci.simulation.getTime() < end:
            traci.simulationStep()
            t = traci.simulation.getTime()
            if t < warmup or int(t) % 10:
                continue
            for e in edges:
                n = traci.edge.getLastStepVehicleNumber(e)
                if n:
                    num += n * traci.edge.getLastStepMeanSpeed(e) / max(limits[e], 0.1)
                    den += n
    finally:
        traci.close()
    return num / den if den else 1.0


def calibrate(net: Path, folder: Path, end: int, target: float, periods: List[float]) -> Dict:
    results = {}
    for p in periods:
        routes = folder / f"calib_{p}.rou.xml"
        random_trips(net, routes, end, p)
        ratio = main_road_speed_ratio(net, routes, end, warmup=end // 3)
        results[p] = round(ratio, 3)
        print(f"period {p:>5} s  ->  main-road speed ratio {ratio:.2f}")
    best = min(results, key=lambda p: abs(results[p] - target))
    return {"target_speed_ratio": target, "tried": results, "chosen_period": best}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--end", type=int, default=3600)
    ap.add_argument("--period", type=float, default=1.0)
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--target-speed-ratio", type=float, default=0.55)
    ap.add_argument("--periods", default="2.0,1.5,1.0,0.7,0.5,0.35")
    args = ap.parse_args()

    folder = OUTPUT / args.name
    net = folder / "area.net.xml"
    if not net.is_file():
        raise SystemExit(f"{net} not found, run reroutz.sim.network first")

    period = args.period
    if args.calibrate:
        report = calibrate(net, folder, args.end, args.target_speed_ratio,
                           [float(x) for x in args.periods.split(",")])
        (folder / "calibration.json").write_text(json.dumps(report, indent=2))
        period = report["chosen_period"]
        print(f"chosen period: {period} s (target ratio {args.target_speed_ratio})")

    random_trips(net, folder / "demand.rou.xml", args.end, period)
    (folder / "demand.json").write_text(json.dumps({"period": period, "end": args.end}, indent=2))
    print(f"demand written to {folder / 'demand.rou.xml'}")


if __name__ == "__main__":
    main()
