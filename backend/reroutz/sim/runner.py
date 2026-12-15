"""
One simulation run: a road is blocked for a while and drivers are handled by
one of four strategies.

  none       nobody is diverted; traffic queues at the block
  naive      every affected driver gets the fastest *free-flow* detour
             (the old ReRoutz behaviour; same as a fixed diversion sign)
  live_app   affected drivers re-plan every minute on current travel times,
             each for themselves (navigation apps, no coordination)
  reroutz    the capacity-aware plan: affected drivers are given detours so
             the split follows the planned shares

All four see exactly the same network, demand, seed and blockage. Drivers are
only handled once they are within `notice_radius_m` of the incident, which is
roughly where police or signs would reach them.

The blocked road keeps a crawl speed instead of being removed, so vehicles
already on it can leave and SUMO doesn't have to delete routes.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from reroutz.graph.store import GraphStore
from reroutz.optimizer.planner import plan_diversion
from reroutz.traffic.models import SegmentReading

from .routes import QuotaAllocator, first_closed_ahead, splice_route
from .sumo_env import binary

STRATEGIES = ("none", "naive", "live_app", "reroutz")
CLOSED_SPEED_MS = 0.5
CHECK_EVERY_S = 10
LIVE_APP_REPLAN_S = 60
SPEED_WINDOW_S = 300


@dataclass
class Scenario:
    net: Path
    routes: Path
    incident: Tuple[float, float]           # lat, lon
    strategy: str
    seed: int = 1
    start_s: int = 900
    duration_s: int = 1800
    end_s: int = 3600
    notice_radius_m: float = 1500
    out_dir: Optional[Path] = None
    gui: bool = False


@dataclass
class RunResult:
    strategy: str
    seed: int
    incident_lat: float
    incident_lon: float
    trips: int = 0
    total_time_loss_veh_h: float = 0.0
    mean_trip_duration_s: float = 0.0
    teleports: int = 0
    max_queue_veh: int = 0
    mean_queue_veh: float = 0.0
    vehicles_handled: int = 0
    reroute_fallbacks: int = 0
    plan_vehicle_hours_saved: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    def to_row(self) -> dict:
        row = asdict(self)
        row["notes"] = "; ".join(self.notes)
        return row


class SimTraffic:
    """Traffic readings measured in the simulation, in the API's format.

    Lets the planner run on the simulated roads with the same code path it
    uses with TomTom: speed in -> estimated load -> plan.
    """

    mode = "sumo (measured)"

    def __init__(self, store: GraphStore):
        self.store = store
        self._sum: Dict[str, float] = {}
        self._n: Dict[str, int] = {}

    def observe(self, sumo_edge: str, speed_ms: float, vehicles: int) -> None:
        if vehicles <= 0:
            return
        self._sum[sumo_edge] = self._sum.get(sumo_edge, 0.0) + speed_ms * vehicles
        self._n[sumo_edge] = self._n.get(sumo_edge, 0) + vehicles

    def edge_reading(self, edge, when=None, allow_live: bool = True) -> SegmentReading:
        data = self.store.G.edges[edge]
        free = float(data.get("speed_kph", 30.0))
        sid = data["sumo_id"]
        current = (self._sum[sid] / self._n[sid]) * 3.6 if self._n.get(sid) else free
        return SegmentReading(min(current, free), free, 1.0, False, "sumo", 0.0)


def _sumo_cmd(sc: Scenario, out: Path) -> List[str]:
    return [
        binary("sumo-gui" if sc.gui else "sumo"),
        "-n", str(sc.net), "-r", str(sc.routes),
        "--seed", str(sc.seed),
        "--begin", "0", "--end", str(sc.end_s),
        "--time-to-teleport", "300",
        "--statistic-output", str(out / "stats.xml"),
        "--tripinfo-output", str(out / "tripinfo.xml"),
        "--no-step-log", "true",
        "--no-warnings", "true",
    ]


def _reroute_free_flow(traci, vid: str) -> None:
    """Fastest route on the global edge weights: free-flow times, except edges given an
    adapted time (closed edges carry a huge one; in live_app runs, the live times)."""
    try:
        traci.vehicle.rerouteTraveltime(vid, currentTravelTimes=False)
    except TypeError:            # older TraCI clients don't have the argument
        traci.vehicle.rerouteTraveltime(vid)


def _load_live_times(traci, edges, closed) -> None:
    """Live-app routing: use each road's current travel time, from the cars on it now.

    TraCI's own "current travel times" mode reads SUMO's aggregated times, which
    stay at free flow unless the rerouting device is on, so a live-app run would
    quietly behave like the naive one. We set the times ourselves instead.
    """
    for e in edges:
        if e not in closed:
            traci.edge.adaptTraveltime(e, traci.edge.getTraveltime(e))


def parse_outputs(out: Path, result: RunResult) -> None:
    trip_file = out / "tripinfo.xml"
    if trip_file.is_file():
        loss = dur = 0.0
        n = 0
        for _, el in ET.iterparse(trip_file):
            if el.tag == "tripinfo":
                loss += float(el.get("timeLoss", 0))
                dur += float(el.get("duration", 0))
                n += 1
                el.clear()
        result.trips = n
        result.total_time_loss_veh_h = round(loss / 3600.0, 2)
        result.mean_trip_duration_s = round(dur / n, 1) if n else 0.0
    stats_file = out / "stats.xml"
    if stats_file.is_file():
        tele = ET.parse(stats_file).getroot().find("teleports")
        if tele is not None:
            result.teleports = int(float(tele.get("total", 0)))


def run(sc: Scenario, store: GraphStore) -> RunResult:
    import traci

    if sc.strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {sc.strategy}")
    out = sc.out_dir or sc.net.parent / "runs" / f"{sc.strategy}_s{sc.seed}"
    out.mkdir(parents=True, exist_ok=True)
    result = RunResult(sc.strategy, sc.seed, sc.incident[0], sc.incident[1])

    # what gets closed, and the roads around it, in SUMO ids
    blocked = store.incident_block(*sc.incident)
    closed: Set[str] = {store.G.edges[e]["sumo_id"] for e in blocked}
    local_edges = [d["sumo_id"] for _, _, d in store.local_subgraph(*sc.incident, sc.notice_radius_m).edges(data=True)]
    sim_traffic = SimTraffic(store)
    junctions = junction_index(store)

    traci.start(_sumo_cmd(sc, out))
    try:
        original_speed = {e: traci.lane.getMaxSpeed(f"{e}_0") for e in closed}
        free_time = {e: traci.lane.getLength(f"{e}_0") / max(original_speed[e], 0.1) for e in closed}
        handled: Dict[str, float] = {}
        allocators: Dict[str, tuple] = {}
        queues: List[int] = []
        active = False

        while traci.simulation.getTime() < sc.end_s and traci.simulation.getMinExpectedNumber() > 0:
            traci.simulationStep()
            t = traci.simulation.getTime()

            if not active and sc.start_s - SPEED_WINDOW_S <= t < sc.start_s and int(t) % CHECK_EVERY_S == 0:
                for e in local_edges:
                    sim_traffic.observe(e, traci.edge.getLastStepMeanSpeed(e), traci.edge.getLastStepVehicleNumber(e))

            if not active and t >= sc.start_s and t < sc.start_s + sc.duration_s:
                active = True
                for e in closed:
                    traci.edge.setMaxSpeed(e, CLOSED_SPEED_MS)
                    traci.edge.adaptTraveltime(e, 1e6)
                if sc.strategy == "reroutz":
                    allocators = _prepare_reroutz(store, sc, sim_traffic, result)

            if active and t >= sc.start_s + sc.duration_s:
                active = False
                for e in closed:
                    traci.edge.setMaxSpeed(e, original_speed[e])
                    traci.edge.adaptTraveltime(e, free_time[e])

            if not active or int(t) % CHECK_EVERY_S:
                continue

            queues.append(sum(traci.edge.getLastStepHaltingNumber(e) for e in local_edges))
            if sc.strategy == "none":
                continue
            if sc.strategy == "live_app":
                _load_live_times(traci, local_edges, closed)

            for e in local_edges:
                for vid in traci.edge.getLastStepVehicleIDs(e):
                    last = handled.get(vid)
                    if last is not None and not (sc.strategy == "live_app" and t - last >= LIVE_APP_REPLAN_S):
                        continue
                    if traci.vehicle.getRoadID(vid).startswith(":"):
                        continue        # inside a junction: SUMO can't change the route here
                    route = traci.vehicle.getRoute(vid)
                    pos = traci.vehicle.getRouteIndex(vid)
                    target = first_closed_ahead(route, pos, closed)
                    if target is None or route[pos] == target:
                        continue
                    _apply(traci, sc.strategy, vid, route, pos, target, closed, allocators, result, junctions)
                    handled[vid] = t

        result.vehicles_handled = len(handled)
        if queues:
            result.max_queue_veh = int(max(queues))
            result.mean_queue_veh = round(sum(queues) / len(queues), 1)
    finally:
        traci.close()

    parse_outputs(out, result)
    return result


def junction_index(store: GraphStore):
    """SUMO edge id -> start junction and -> end junction (graph node ids)."""
    start_of, end_of = {}, {}
    for u, v, d in store.G.edges(data=True):
        start_of[d["sumo_id"]] = u
        end_of[d["sumo_id"]] = v
    return start_of, end_of


def _prepare_reroutz(store, sc, sim_traffic, result) -> Dict[str, Tuple[QuotaAllocator, List[Optional[List[str]]], List[List[str]]]]:
    """Per closed edge: an allocator over every route in the plan, weighted by planned flow.

    Options are the local detours, the upstream detours, and None for the
    traffic the plan could not place (those vehicles find their own way).
    """
    plan = plan_diversion(store, sc.incident, traffic=sim_traffic, radius_m=sc.notice_radius_m)
    if plan["status"] != "success":
        result.notes.append(f"plan failed: {plan['status']}")
        return {}
    result.plan_vehicle_hours_saved = plan["comparison"]["vehicle_hours_saved_vs_naive"]

    def sumo_ids(x):
        return [store.G.edges[tuple(e)]["sumo_id"] for e in x["edges"]]

    allocators = {}
    for d in plan["directions"]:
        local = [x for x in d["detours"] if x["flow_vph"] > 0]
        upstream = [x for x in (d["upstream"] or {}).get("detours", []) if x["flow_vph"] > 0]
        if not local and not upstream:
            continue
        options = [sumo_ids(x) for x in local + upstream] + [None]
        weights = [x["flow_vph"] for x in local + upstream] + [d["unplaced_vph"]]
        entry = (QuotaAllocator(weights), options, [sumo_ids(x) for x in local])
        # a block can be several OSM pieces; a vehicle meets whichever comes first on its route
        for piece in d.get("closed_stretch") or [d["closed_edge"]]:
            allocators[store.G.edges[tuple(piece)]["sumo_id"]] = entry
    return allocators


def _apply(traci, strategy, vid, route, pos, target, closed, allocators, result, junctions) -> None:
    if strategy == "naive":
        _reroute_free_flow(traci, vid)
    elif strategy == "live_app":
        _reroute_free_flow(traci, vid)       # on the live times loaded this step
    elif strategy == "reroutz":
        if target not in allocators:
            _reroute_free_flow(traci, vid)
            result.reroute_fallbacks += 1
            return
        allocator, options, local = allocators[target]
        choice = options[allocator.next()]
        if choice is None:
            # traffic the plan had no room for: it queues and finds its own way
            _reroute_free_flow(traci, vid)
            return
        new_route = splice_route(route, pos, closed, choice, *junctions)
        for detour in local:
            if new_route is not None:
                break
            # already past the upstream split: use a local detour instead
            new_route = splice_route(route, pos, closed, detour, *junctions)
        if new_route is None:
            # arriving from a road the plan doesn't cover
            _reroute_free_flow(traci, vid)
            result.reroute_fallbacks += 1
            return
        try:
            traci.vehicle.setRoute(vid, new_route)
        except traci.TraCIException:
            # SUMO rejects routes that need a turn the junction doesn't allow
            _reroute_free_flow(traci, vid)
            result.reroute_fallbacks += 1
