"""
Deployment worked out from the diversion plan.

Instead of guessing a head count from incident features, we look at what the
diversion actually needs on the ground and staff that. The main assumption is
that one officer can steer about OFFICER_VPH vehicles an hour through a
junction (hand signals at a busy Bengaluru junction move roughly one vehicle
every five seconds).

  incident site      2 officers to secure it, +1 for high priority.
                     Partial closure: +1 to run the merge past the blocked
                     lane when more than BUSY_MERGE_VPH still pass.
                     Barricades: full closure 1 per lane in each closed
                     direction; partial closure 2 per direction (a taper).
  diversion start    where traffic is turned off the closed road:
                     ceil(vehicles turned / OFFICER_VPH) officers, 1 to 3,
                     +1 if the detours are already congested.
                     Barricades: closed lanes + 1 when the road is shut,
                     otherwise 1 with a sign.
  upstream split     where the main road's traffic is sent away early:
                     ceil(vehicles diverted / OFFICER_VPH), 1 to 3,
                     2 barricades to channel the lane, plus a warning sign.
  turn junctions     real turns on the local and upstream routes (onto a
                     different road, not a bend or a name change), on routes
                     carrying at least MIN_TURN_FLOW_VPH. A route's first
                     turn, where drivers leave a road they know, gets an
                     officer from FIRST_TURN_VPH; later turns from
                     BUSY_TURN_VPH. Quieter turns get a diversion sign.
                     ceil(flow / OFFICER_VPH) officers, 1 to 2.
                     At most MAX_TURN_POSTS staffed turns per direction.

The numbers are rules, not a trained model: there is no historical record of
how many officers were actually sent, so we keep the logic visible and
explain every officer in the output.

How long the incident will last (the clearance model's survival curve) then
decides which posts are worth setting up. A post is ready when its last
officer arrives plus SETUP_MIN; if the road is more likely than not to be
clear by then, the post is skipped, together with the turns and signs that
only make sense with it. A 20-minute breakdown doesn't get an upstream post
2 km away; a 3-hour accident does. The same curve decides whether relief
shifts are needed.

Officers are then sent from police stations by solving an assignment problem
(Hungarian algorithm) on travel time over the road graph. The station whose
area the incident is in leads: officers from any other station cost an extra
OTHER_STATION_PENALTY_S, so neighbours are only called in when the home
station runs out of officers (or can't reach a post at all). The penalty is
larger at the posts that run the diversion (site, diversion points) than at
turns, so the home station's officers go there first and helpers take the
turns. Each post is then staffed by one station where possible, so a team
shares an inspector and a radio channel.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import networkx as nx
import numpy as np
from scipy.optimize import linear_sum_assignment

from reroutz.graph.store import GraphStore
from reroutz.ml.survival import SurvivalCurve

from .stations import Station

OFFICER_VPH = 700
BUSY_MERGE_VPH = 600
MIN_TURN_FLOW_VPH = 100
FIRST_TURN_VPH = 200        # ~3 vehicles a minute: fewer than that, a sign does the job
BUSY_TURN_VPH = 300
MAX_TURN_POSTS = 6
CONGESTED_VC = 1.0
MAX_RESPONSE_S = 45 * 60
LONG_INCIDENT_MIN = 240
# a few minutes of driving matter less than one chain of command: officers from a station
# other than the incident's own count as this much slower. More at the posts that run the
# diversion, so the home station staffs those first and helpers take the turns.
CORE_POSTS = ("incident", "diversion_start", "upstream_split")
OTHER_STATION_PENALTY_S = {"core": 30 * 60, "turn": 5 * 60}

# clearance-aware decisions
SETUP_MIN = 5                       # minutes to put out barricades and signs once there
WORTH_IF_STILL_BLOCKED = 0.5        # set up a post only if the road is probably still blocked when it's ready
SHIFT_MIN = 240
RELIEF_IF_STILL_BLOCKED = 0.25
# impact is counted over the next 12 hours of operations: the data has a long tail of incidents
# closed days later (often paperwork), and nobody keeps officers at a diversion for days
IMPACT_HORIZON_MIN = 12 * 60


@dataclass
class ControlPoint:
    kind: str                      # incident | diversion_start | upstream_split | turn | sign
    node: int
    lat: float
    lon: float
    officers: int
    barricades: int
    reasons: List[str] = field(default_factory=list)
    assigned: List[dict] = field(default_factory=list)
    signs: int = 0
    # split points this post serves (a turn on a detour is only useful if its split is staffed)
    depends_on: List[int] = field(default_factory=list)


def about(vph: float) -> str:
    """A traffic flow the way people say it: "about 1,260 vehicles an hour"."""
    step = 10 if vph < 1000 else 50
    return f"about {int(round(vph / step) * step):,} vehicles an hour"


def officers_word(n: int) -> str:
    return f"{n} officer" if n == 1 else f"{n} officers"


def officers_for(vph: float, low: int = 1, high: int = 3) -> int:
    return max(low, min(high, math.ceil(vph / OFFICER_VPH)))


def _is_high(priority: str) -> bool:
    return str(priority).lower() in ("high", "critical", "p0", "p1")


class _Posts:
    """Control points keyed by junction, so two jobs at one junction share a post."""

    def __init__(self, store: GraphStore):
        self.store = store
        self.points: List[ControlPoint] = []
        self.by_node: Dict[int, ControlPoint] = {}

    def add(self, kind: str, node: int, officers: int, barricades: int, reasons: List[str], signs: int = 0,
            depends_on: Sequence[int] = ()):
        if node in self.by_node:
            p = self.by_node[node]
            p.officers += officers
            p.barricades += barricades
            p.signs += signs
            p.reasons += reasons
            p.depends_on += [n for n in depends_on if n not in p.depends_on]
            if kind not in p.kind.split(" + "):
                p.kind += f" + {kind}"
            return p
        lat, lon = self.store.node_latlon(node)
        p = ControlPoint(kind, node, lat, lon, officers, barricades, list(reasons), signs=signs,
                         depends_on=list(depends_on))
        self.points.append(p)
        self.by_node[node] = p
        return p


def _site(posts: _Posts, plan: dict, priority: str):
    lat, lon = plan["incident"]["lat"], plan["incident"]["lon"]
    node = posts.store.nearest_node(lat, lon)
    full = plan.get("closure", "full") == "full"
    dirs = plan.get("directions", [])

    officers, why = 2, ["2 officers to secure the incident site"]
    if _is_high(priority):
        officers += 1
        why.append(f"1 more because it is {str(priority).lower()} priority")
    if full:
        barricades = sum(int(d.get("closed_lanes", 1)) for d in dirs) or 2
        why.append(f"{barricades} barricades to close the road (one per lane)")
    else:
        barricades = 2 * max(len(dirs), 1)
        why.append(f"{barricades} barricades to guide traffic past the blocked lane")
        passing = max((d.get("passing_vph", 0.0) for d in dirs), default=0.0)
        if passing > BUSY_MERGE_VPH:
            officers += 1
            why.append(f"1 more to keep traffic merging past the blocked lane ({about(passing)})")
    p = posts.add("incident", node, officers, barricades, why)
    p.lat, p.lon = lat, lon


def _split(posts: _Posts, d: dict, full: bool):
    detours = d["detours"]
    if not detours:
        return
    turned = d.get("diverted_locally_vph", 0.0) + d.get("unplaced_vph", 0.0)
    road = d.get("closed_road", "the closed road")
    n = officers_for(turned)
    why = [f"{officers_word(n)} to turn traffic off {road} ({about(turned)})"]
    used = [x for x in detours if x["flow_vph"] > 0]
    worst = max((x["max_vc"] for x in used), default=0.0)
    if worst > CONGESTED_VC:
        n += 1
        why.append("1 more because the detour roads are already busy")
    if full:
        barricades = int(d.get("closed_lanes", 1)) + 1
        why.append(f"{barricades} barricades to block the way ahead")
    else:
        barricades = 1
        why.append("1 barricade and a sign pointing to the detour")
    posts.add("diversion_start", detours[0]["split_node"], n, barricades, why, signs=1)


def _upstream(posts: _Posts, d: dict):
    up = d.get("upstream")
    if not up:
        return
    vph = up["diverted_vph"]
    n = officers_for(vph)
    why = [
        f"{officers_word(n)} to send traffic off {up['arriving_on']} "
        f"{up['distance_before_m'] / 1000:.1f} km before the incident ({about(vph)})",
        "2 barricades and a warning sign before the junction",
    ]
    posts.add("upstream_split", up["split_node"], n, 2, why, signs=1)


def _turns(posts: _Posts, detours: List[dict], limit: int) -> int:
    """Turn posts for one closed direction (local and upstream routes together).

    Returns how many staffed posts were added.
    """
    flow_at: Dict[int, float] = {}
    onto: Dict[int, str] = {}
    splits: Dict[int, List[int]] = {}
    first: List[int] = []
    for x in sorted(detours, key=lambda x: x["flow_vph"], reverse=True):
        if x["flow_vph"] < MIN_TURN_FLOW_VPH:
            continue
        for i, t in enumerate(x.get("turns", [])):
            flow_at[t["node"]] = flow_at.get(t["node"], 0.0) + x["flow_vph"]
            onto.setdefault(t["node"], t.get("onto") or "the detour")
            splits.setdefault(t["node"], [])
            if x.get("split_node") is not None and x["split_node"] not in splits[t["node"]]:
                splits[t["node"]].append(x["split_node"])
            if i == 0 and t["node"] not in first:
                first.append(t["node"])

    later = sorted((n for n in flow_at if n not in first), key=flow_at.get, reverse=True)
    added = 0
    for node in first + later:
        if node in posts.by_node:
            continue
        flow = flow_at[node]
        busy = flow >= (FIRST_TURN_VPH if node in first else BUSY_TURN_VPH)
        if added < limit and busy:
            n = officers_for(flow, high=2)
            posts.add("turn", node, n, 0, [f"{officers_word(n)} to direct drivers onto {onto[node]} ({about(flow)})"],
                      depends_on=splits[node])
            added += 1
        else:
            posts.add("sign", node, 0, 0, [f"Sign for drivers turning onto {onto[node]}"], signs=1,
                      depends_on=splits[node])
    return added


def control_points(store: GraphStore, plan: dict, priority: str = "medium") -> List[ControlPoint]:
    posts = _Posts(store)
    _site(posts, plan, priority)
    full = plan.get("closure", "full") == "full"
    for d in plan.get("directions", []):
        _split(posts, d, full)
        _upstream(posts, d)
        routes = d["detours"] + (d["upstream"]["detours"] if d.get("upstream") else [])
        _turns(posts, routes, MAX_TURN_POSTS)
    return posts.points


def travel_times_to(store: GraphStore, targets: Sequence[int], cutoff_s: float = MAX_RESPONSE_S) -> Dict[int, Dict[int, float]]:
    """Seconds from every node to each target (Dijkstra on the reversed graph)."""
    rev = store.G.reverse(copy=False)
    weight = store.weight_fn()

    def rev_weight(u, v, data):
        # reversed view hands us the edge (v -> u) of the original graph
        return weight(v, u, data)

    out = {}
    for t in set(targets):
        out[t] = nx.single_source_dijkstra_path_length(rev, t, cutoff=cutoff_s, weight=rev_weight)
    return out


def home_station(store: GraphStore, stations: Sequence[Station], lat: float, lon: float) -> Optional[int]:
    """Index of the station responsible for the incident: the one whose area centre is nearest.

    Station positions are the centres of the areas they handled in the data
    (see stations.py), so the nearest centre is the best stand-in for jurisdiction.
    """
    if not stations:
        return None
    return min(range(len(stations)), key=lambda j: store.distance_m(lat, lon, stations[j].lat, stations[j].lon))


def assign_officers(store: GraphStore, points: List[ControlPoint], stations: Sequence[Station],
                    home: Optional[int] = None) -> dict:
    """Send officers from stations to control points.

    Hungarian algorithm on travel time, plus OTHER_STATION_PENALTY_S for every
    officer who isn't from the `home` station (more at core posts than at
    turns): the home station staffs the site and diversion points first, then
    what it can of the rest, and neighbours fill the gap. Then a post whose
    officers still come from two stations is handed to one station that can
    staff all of it, if any can.
    """
    slots = [(i, p) for i, p in enumerate(points) for _ in range(p.officers)]
    lead = stations[home].name if home is not None and stations else None
    if not slots or not stations:
        return {"assigned": 0, "unfilled": len(slots), "max_eta_min": None, "mean_eta_min": None,
                "lead_station": lead, "lead_officers": 0, "support_stations": []}

    station_nodes = [store.nearest_node(s.lat, s.lon) for s in stations]
    times = travel_times_to(store, [p.node for p in points])

    def travel(i: int, j: int) -> Optional[float]:
        """Seconds from station j to post i, None if it can't get there in MAX_RESPONSE_S."""
        return times[points[i].node].get(station_nodes[j])

    officers = [j for j, s in enumerate(stations) for _ in range(s.officers_available)]
    big = 1e7
    cost = np.full((len(slots), len(officers)), big)
    for r, (i, p) in enumerate(slots):
        penalty = OTHER_STATION_PENALTY_S["core" if any(k in p.kind for k in CORE_POSTS) else "turn"]
        for c, j in enumerate(officers):
            t = travel(i, j)
            if t is not None:
                cost[r, c] = t + (0.0 if home is None or j == home else penalty)

    rows, cols = linear_sum_assignment(cost)
    team: Dict[int, Dict[int, int]] = {}            # post -> {station: officers}
    for r, c in zip(rows, cols):
        if cost[r, c] >= big:
            continue
        crew = team.setdefault(slots[r][0], {})
        crew[officers[c]] = crew.get(officers[c], 0) + 1

    # one team per post: a post split between stations goes to one station that has enough
    # officers left, the home station first, otherwise the nearest
    spare = [s.officers_available for s in stations]
    for crew in team.values():
        for j, n in crew.items():
            spare[j] -= n
    for i, crew in team.items():
        if len(crew) < 2:
            continue
        need = sum(crew.values())
        able = [j for j in range(len(stations)) if travel(i, j) is not None and spare[j] + crew.get(j, 0) >= need]
        if not able:
            continue
        best = min(able, key=lambda j: (j != home, travel(i, j)))
        for j, n in crew.items():
            spare[j] += n
        spare[best] -= need
        team[i] = {best: need}

    etas: List[float] = []
    by_station: Dict[int, int] = {}
    for i, p in enumerate(points):
        crew = team.get(i, {})
        p.assigned = sorted(
            ({"station": stations[j].name, "officers": n, "eta_min": round(travel(i, j) / 60.0, 1)} for j, n in crew.items()),
            key=lambda e: e["eta_min"],
        )
        for j, n in crew.items():
            etas += [travel(i, j) / 60.0] * n
            by_station[j] = by_station.get(j, 0) + n
    return {
        "assigned": len(etas),
        "unfilled": len(slots) - len(etas),
        "max_eta_min": round(max(etas), 1) if etas else None,
        "mean_eta_min": round(float(np.mean(etas)), 1) if etas else None,
        "lead_station": lead,
        "lead_officers": by_station.get(home, 0) if home is not None else 0,
        "support_stations": sorted(
            ({"station": stations[j].name, "officers": n} for j, n in by_station.items() if j != home),
            key=lambda e: -e["officers"],
        ),
    }


def _ready_minutes(p: ControlPoint) -> Optional[float]:
    if not p.assigned:
        return None
    return max(a["eta_min"] for a in p.assigned) + SETUP_MIN


def prune_by_clearance(points: List[ControlPoint], curve: SurvivalCurve):
    """Split posts into (kept, skipped) by how likely the road is still blocked when each is ready.

    The incident site is always kept. Turn posts and signs whose split points
    were all skipped go too: nobody is being diverted past them.
    """
    skipped_nodes = set()
    for p in points:
        if p.kind.startswith("incident") or p.officers == 0:
            continue
        ready = _ready_minutes(p)
        if ready is not None and curve.at(ready) < WORTH_IF_STILL_BLOCKED:
            skipped_nodes.add(p.node)
            p.reasons.append(f"Skipped: it would take ~{ready:.0f} min to set up, and the road will "
                             f"probably be clear by then ({curve.at(ready):.0%} chance it is still blocked)")

    staffed = {p.node for p in points if p.node not in skipped_nodes}
    for p in points:
        if p.node in skipped_nodes or p.kind.startswith("incident"):
            continue
        if p.depends_on and not any(n in staffed for n in p.depends_on):
            skipped_nodes.add(p.node)
            p.reasons.append("Skipped: the diversion it belongs to is not being set up")
    kept = [p for p in points if p.node not in skipped_nodes]
    skipped = [p for p in points if p.node in skipped_nodes]
    return kept, skipped


def expected_impact(diversion_plan: dict, deployment: Optional[dict], clearance: Optional[dict]) -> Optional[dict]:
    """Per-hour figures of the plan times how long the road is expected to stay blocked.

    The blocked time is the area under the survival curve over the next
    IMPACT_HORIZON_MIN minutes. Assumes today's traffic level holds for the
    whole incident; it is an order of magnitude for the control room, not a
    forecast.
    """
    if not clearance or diversion_plan.get("status") != "success":
        return None
    if clearance.get("survival_curve"):
        minutes = SurvivalCurve(clearance["survival_curve"]).mean(IMPACT_HORIZON_MIN)
    else:
        minutes = min(clearance["expected_minutes"], IMPACT_HORIZON_MIN)
    hours = minutes / 60.0
    dirs = diversion_plan.get("directions", [])
    rerouted = sum(d["diverted_locally_vph"] + d["diverted_upstream_vph"] for d in dirs)
    no_route = sum(d["unplaced_vph"] for d in dirs)
    saved = (diversion_plan.get("comparison") or {}).get("vehicle_hours_saved_vs_naive", 0.0)
    officers = (deployment or {}).get("total_officers", 0)
    return {
        "expected_blocked_hours": round(hours, 2),
        "horizon_hours": IMPACT_HORIZON_MIN // 60,
        "vehicles_rerouted": int(round(rerouted * hours)),
        "vehicles_with_no_route": int(round(no_route * hours)),
        "vehicle_hours_saved_vs_naive": round(saved * hours, 1),
        "officer_hours": round(officers * hours, 1),
        "assumption": "today's traffic level holds while the road is blocked",
    }


def plan_deployment(store: GraphStore, diversion_plan: dict, stations: Sequence[Station],
                    priority: str = "medium",
                    clearance: Optional[dict] = None) -> dict:
    if diversion_plan.get("status") != "success":
        return {"status": "error", "message": "Deployment needs a successful diversion plan."}

    points = control_points(store, diversion_plan, priority)
    home = home_station(store, stations, diversion_plan["incident"]["lat"], diversion_plan["incident"]["lon"])
    summary = assign_officers(store, points, stations, home)

    curve = SurvivalCurve(clearance["survival_curve"]) if clearance and clearance.get("survival_curve") else None
    skipped: List[ControlPoint] = []
    if curve is not None:
        points, skipped = prune_by_clearance(points, curve)
        if skipped:
            for p in points:
                p.assigned = []
            summary = assign_officers(store, points, stations, home)
        for p in points:
            ready = _ready_minutes(p)
            if ready is not None and p.officers:
                p.reasons.append(f"In place in ~{ready:.0f} min ({curve.at(ready):.0%} chance the road is still "
                                 "blocked then)")

    notes = []
    unplaced = sum(d.get("unplaced_vph", 0.0) for d in diversion_plan.get("directions", []))
    if unplaced > 1:
        notes.append(
            f"{about(unplaced).capitalize()} have no free route and will queue. Warn drivers further "
            "out: signs, radio, map apps."
        )
    if not diversion_plan.get("diversion_needed", True):
        notes.append("No diversion needed: the open lanes can carry today's traffic.")
    relief = 0
    if curve is not None:
        still = curve.at(SHIFT_MIN)
        if still >= RELIEF_IF_STILL_BLOCKED:
            relief = sum(p.officers for p in points)
            notes.append(f"This may outlast a {SHIFT_MIN // 60}-hour shift ({still:.0%} chance): "
                         f"arrange relief for {relief} officers.")
    elif clearance and (clearance.get("median_minutes") or 0) > LONG_INCIDENT_MIN:
        notes.append(
            f"Expected to last about {clearance['median_minutes'] / 60:.1f} h "
            f"(P90 {clearance['p90_minutes'] / 60:.1f} h): plan a relief shift for every post."
        )
    if skipped:
        n = sum(p.officers for p in skipped)
        notes.append(f"{len(skipped)} post(s) skipped, saving {n} officers: the road will probably be "
                     "clear before they could be set up.")
    if summary["unfilled"]:
        notes.append(f"{summary['unfilled']} post(s) can't be staffed from stations within "
                     f"{MAX_RESPONSE_S // 60} minutes: request backup.")
    notes.append("Station positions are approximate (centre of each station's incident area).")

    return {
        "status": "success",
        "total_officers": sum(p.officers for p in points),
        "total_barricades": sum(p.barricades for p in points),
        "total_signs": sum(p.signs for p in points),
        "control_points": [
            {
                "kind": p.kind, "node": p.node, "lat": p.lat, "lon": p.lon,
                "officers": p.officers, "barricades": p.barricades, "signs": p.signs,
                "reasons": p.reasons, "sent_from": p.assigned,
            }
            for p in points
        ],
        "skipped_points": [
            {"kind": p.kind, "lat": p.lat, "lon": p.lon, "officers": p.officers, "reasons": p.reasons}
            for p in skipped
        ],
        "relief_officers": relief,
        "dispatch": summary,
        "notes": notes,
        "basis": "Posts from the diversion plan with explicit rules; which posts are worth setting up "
                 "from the clearance model's survival curve.",
    }
