"""
Diversion plan for one incident.

Steps:
  1. close the incident's road (and every other active incident's road)
  2. estimate the current load on every road nearby (live or simulated
     traffic, or a default load when there is no traffic service)
  3. local stage: for each closed direction, find diverse detours around the
     block, work out how much traffic they can absorb (max flow on their spare
     capacity) and split that amount with Frank-Wolfe (system optimum)
  4. upstream stage: whatever the side streets can't take is diverted earlier,
     at a junction on the main road up to ~2 km before the block, onto other
     main roads
  5. compare the local split with the naive plan (everyone on the fastest
     detour) and with uncoordinated drivers (user equilibrium)
"""

from __future__ import annotations

import math
import time
from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

import networkx as nx

from reroutz.config import settings
from reroutz.graph.store import ROAD_RANK, EdgeKey, GraphStore

from .assignment import AssignmentResult, ODDemand, added_vehicle_hours, all_on_fastest, assign
from .candidates import Detour, find_detours, penalty_detours, simple_routing_graph
from .capacity import EdgeState, edge_states, lanes_per_direction

LatLon = Tuple[float, float]

# load assumed on every road when we have no traffic data (share of capacity)
DEFAULT_VC = 0.5
MIN_DEMAND_VPH = 50.0
# how many junctions before / after a closed road the local stage may start / end
MAX_DIVERSION_DEPTH = 3
MAX_ENDPOINT_TRIES = 60
# how full a detour road may get while an incident lasts (share of capacity)
ACCEPTABLE_VC = 1.2

# upstream stage: where along the main road we look for an earlier diversion point
UPSTREAM_MIN_M = 300
UPSTREAM_MAX_M = 2000
UPSTREAM_TRIES = 6
# below this, an extra post further back isn't worth an officer: the main diversion point copes
UPSTREAM_MIN_VPH = 100
UPSTREAM_MARGIN_M = 1000
# how far (seconds of driving) a split point may be from its rejoin point
UPSTREAM_CUTOFF_S = 900
# a main road may bend back towards the block by this much before we stop following it
CHAIN_SLACK_M = 50
MAIN_ROADS = {"motorway", "trunk", "primary", "secondary", "tertiary"}

# a change of direction this sharp, measured over TURN_MEASURE_M either side, counts as a turn
TURN_ANGLE_DEG = 40
TURN_MEASURE_M = 80
# unnamed pieces shorter than this (slip lanes, junction connectors) are part of the next road
CONNECTOR_M = 150

# partial closure (one lane blocked): share of capacity still getting past.
# On a one-lane carriageway vehicles squeeze past using the other side.
SINGLE_LANE_PASSING = 0.4


# ------------------------------------------------------------------ geometry helpers

def _closed_directions(store: GraphStore, target: LatLon) -> List[Tuple[EdgeKey, List[EdgeKey]]]:
    """Each blocked direction as (its main edge, the whole blocked stretch in driving order).

    The stretch can be several OSM pieces (see GraphStore.incident_stretch);
    detours go from its first node to its last. The main edge, the longest
    piece, stands for the road: its traffic, lanes and name.
    """
    forward = store.incident_stretch(*target)
    stretches = [forward]
    back = []
    for u, v, _ in reversed(forward):
        keys = store.edges_between(v, u)
        if not keys:
            back = []
            break
        back.append(min(keys, key=lambda e: store.G.edges[e].get("length", 0.0)))
    if back:
        stretches.append(back)
    return [(max(st, key=lambda e: store.G.edges[e].get("length", 0.0)), st) for st in stretches]


def _bearing(store: GraphStore, a: int, b: int) -> float:
    (lat1, lon1), (lat2, lon2) = store.node_latlon(a), store.node_latlon(b)
    dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    dy = lat2 - lat1
    return math.degrees(math.atan2(dx, dy)) % 360


def _metres(store: GraphStore, a: int, b: int) -> float:
    (lat1, lon1), (lat2, lon2) = store.node_latlon(a), store.node_latlon(b)
    dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2)) * 111_320
    dy = (lat2 - lat1) * 110_540
    return math.hypot(dx, dy)


def _turn_angle(store: GraphStore, a: int, b: int, c: int) -> float:
    """Change of heading (0-180 degrees) when driving a -> b -> c."""
    change = abs(_bearing(store, a, b) - _bearing(store, b, c)) % 360
    return min(change, 360 - change)


def _degree(store: GraphStore, n: int) -> int:
    return len(set(store.G.successors(n)) | set(store.G.predecessors(n)))


def _heading_over(store: GraphStore, nodes: Sequence[int], i: int, metres: float, forward: bool) -> float:
    """Heading of the route over roughly `metres` before (or after) nodes[i].

    Measured over a stretch rather than one edge, so the little kinks of a
    junction's slip lanes don't look like turns.
    """
    j, run = i, 0.0
    while run < metres:
        k = j + 1 if forward else j - 1
        if k < 0 or k >= len(nodes):
            break
        run += _metres(store, nodes[j], nodes[k])
        j = k
    if j == i:
        return 0.0
    return _bearing(store, nodes[i], nodes[j]) if forward else _bearing(store, nodes[j], nodes[i])


def real_turns(store: GraphStore, nodes: Sequence[int], skip_onto: Sequence[str] = ()) -> List[Tuple[int, str]]:
    """Junctions where a driver on this route has to turn onto another road.

    The route is cut into named roads; short unnamed pieces (slip lanes,
    junction connectors) belong to the road they lead onto. A turn is a move
    onto a road with a different name and a change of heading of at least
    TURN_ANGLE_DEG measured over ~80 m, so a road changing its name (a
    flyover becoming an underpass) or bending is not a turn. Moves onto a
    road in `skip_onto` (the closed road, which the route rejoins at the end)
    are left out. Returns (junction node, road turned onto) pairs.
    """
    if len(nodes) < 3:
        return []
    names = [road_label(store, (a, b, store.cheapest_edge(a, b)[0])) for a, b in zip(nodes, nodes[1:])]
    lengths = [_metres(store, a, b) for a, b in zip(nodes, nodes[1:])]
    # slip roads and short unnamed connectors take the name of what comes next
    for i in range(len(names) - 2, -1, -1):
        if names[i] == "unnamed slip road" or names[i].startswith("unnamed") and lengths[i] < CONNECTOR_M:
            names[i] = names[i + 1]
    # a slip road at the very end is the route merging back into the road it left
    if skip_onto and names[-1] == "unnamed slip road":
        j = len(names) - 1
        while j >= 0 and names[j] == "unnamed slip road":
            names[j] = skip_onto[0]
            j -= 1

    out = []
    i = 0
    while i < len(names) - 1:
        if names[i + 1] == names[i]:
            i += 1
            continue
        # the road changes at node i+1; the new road's first named edge may be further on
        junction = i + 1
        before = _heading_over(store, nodes, junction, TURN_MEASURE_M, forward=False)
        after = _heading_over(store, nodes, junction, TURN_MEASURE_M, forward=True)
        change = abs(before - after) % 360
        onto = names[i + 1]
        if min(change, 360 - change) >= TURN_ANGLE_DEG and onto not in skip_onto and 0 < junction < len(nodes) - 1:
            out.append((nodes[junction], onto))
        i += 1
    return out


def road_label(store: GraphStore, e: EdgeKey) -> str:
    """The road's name, or its class when OSM has no name for it."""
    name = store.road_name(e[0], e[1], default="")
    if name:
        return name
    hw = store.G.edges[e].get("highway", "")
    if isinstance(hw, list):
        hw = hw[0] if hw else ""
    hw = str(hw)
    if hw.endswith("_link"):
        return "unnamed slip road"
    return f"unnamed {hw.replace('_', ' ')} road" if hw else "unnamed road"


def _rank(data: dict) -> int:
    hw = data.get("highway", "")
    if isinstance(hw, list):
        hw = hw[0] if hw else ""
    return ROAD_RANK.get(str(hw).replace("_link", ""), 1)


def main_road_chain(store: GraphStore, start: int, upstream: bool, max_m: float,
                    came_from: Optional[int] = None, avoid: Sequence[int] = ()) -> List[Tuple[int, float]]:
    """Follow the main road away from `start` (backwards if upstream).

    At each junction we keep to the most important road, and between equal
    roads to the one that goes straightest, so the chain is the way most of
    the traffic arrives (or leaves). `came_from` is the node on the other
    side of the block (and `avoid` the rest of the blocked stretch), so the
    chain never heads back through it, and the
    chain stops if the road starts curving back towards the block (ring
    roads), since a split point there is not really "before" it. Returns
    (node, metres from start) pairs, nearest first.
    """
    out, seen = [], {start, *avoid} | ({came_from} if came_from is not None else set())
    node, prev, dist = start, came_from, 0.0
    while dist < max_m:
        if upstream:
            options = [(p, d) for p, _, d in store.G.in_edges(node, data=True) if p not in seen]
        else:
            options = [(s, d) for _, s, d in store.G.out_edges(node, data=True) if s not in seen]
        here = _metres(store, start, node)
        options = [o for o in options if _metres(store, start, o[0]) >= here - CHAIN_SLACK_M]
        if not options:
            break
        turn = (lambda n: _turn_angle(store, prev, node, n)) if prev is not None else (lambda n: 0.0)
        nxt, data = max(options, key=lambda o: (_rank(o[1]), -turn(o[0])))
        dist += float(data.get("length", 0.0))
        seen.add(nxt)
        out.append((nxt, dist))
        prev, node = node, nxt
    return out


# ------------------------------------------------------------------ local stage

def _bfs_layers(D: nx.DiGraph, start: int, depth: int, upstream: bool) -> List[int]:
    """Nodes up to `depth` junctions before (upstream) or after `start`, nearest first."""
    nxt = D.predecessors if upstream else D.successors
    seen, frontier, order = {start}, [start], [start]
    for _ in range(depth):
        new = []
        for n in frontier:
            for m in nxt(n):
                if m not in seen:
                    seen.add(m)
                    new.append(m)
        order += new
        frontier = new
    return order


def _detours_for(D, states, u: int, v: int, k: int, max_depth: int = MAX_DIVERSION_DEPTH):
    """Detours around the closed edge u->v.

    Normally traffic is turned away at u and rejoins at v. On one-way service
    roads and flyover ramps u often has no other exit, so we widen the start
    upstream and the rejoin point downstream a junction at a time.
    """
    if u not in D or v not in D:
        upstream = [u] if u in D else []
        downstream = [v] if v in D else []
    else:
        upstream = _bfs_layers(D, u, max_depth, upstream=True)
        downstream = _bfs_layers(D, v, max_depth, upstream=False)
    tries = 0
    for origin in upstream:
        for dest in downstream:
            if origin == dest:
                continue
            found = find_detours(D, states, origin, dest, k=k)
            if found:
                return found
            tries += 1
            if tries >= MAX_ENDPOINT_TRIES:
                return []
    return []


def absorbable_vph(detours, states: Dict[EdgeKey, EdgeState], origin: int, dest: int) -> float:
    """How much diverted traffic the detours can take before roads pass ACCEPTABLE_VC.

    Max flow from the split junction to the rejoin junction over the detours'
    roads, each road offering only its spare room. Detours that share a road
    share its spare room.
    """
    F = nx.DiGraph()
    for d in detours:
        for e in d.edges:
            st = states[e]
            spare = max(0.0, ACCEPTABLE_VC * st.capacity - st.base_flow)
            u, v, _ = e
            if F.has_edge(u, v):
                F[u][v]["capacity"] = max(F[u][v]["capacity"], spare)
            else:
                F.add_edge(u, v, capacity=spare)
    if origin not in F or dest not in F:
        return 0.0
    return float(nx.maximum_flow_value(F, origin, dest))


def _demand(state: Optional[EdgeState]) -> float:
    if state is None:
        return MIN_DEMAND_VPH
    return max(MIN_DEMAND_VPH, state.base_flow)


def passing_capacity(state: Optional[EdgeState], lanes: int, closure: str) -> float:
    """Vehicles per hour that still get past the incident."""
    if closure == "full" or state is None:
        return 0.0
    if lanes <= 1:
        return SINGLE_LANE_PASSING * state.capacity
    return state.capacity * (lanes - 1) / lanes


# ------------------------------------------------------------------ upstream stage

def _with_extra_load(states: Dict[EdgeKey, EdgeState], extra: Dict[EdgeKey, float]) -> Dict[EdgeKey, EdgeState]:
    """States where the local stage's diverted traffic counts as existing load."""
    return {e: (replace(st, base_flow=st.base_flow + extra[e]) if extra.get(e) else st) for e, st in states.items()}


def _without_straight_on(graph: nx.DiGraph, a: int, b: int):
    """Temporarily drop a -> b: diverted traffic must actually turn at the split."""
    data = graph.edges[a, b] if graph.has_edge(a, b) else None
    if data is not None:
        graph.remove_edge(a, b)
    return data


def _upstream_pairs(graph: nx.DiGraph, ups, downs, towards) -> List[Tuple[int, int, float]]:
    """(split, rejoin, metres before the block) worth a full detour search.

    One Dijkstra from each split point is enough to see which rejoin points
    it can reach; we keep the reachable one nearest to the block.
    """
    pairs = []
    for origin, dist_before in ups:
        if origin not in graph:
            continue
        removed = _without_straight_on(graph, origin, towards[origin])
        try:
            reach = nx.single_source_dijkstra_path_length(graph, origin, cutoff=UPSTREAM_CUTOFF_S, weight="cost")
        finally:
            if removed is not None:
                graph.add_edge(origin, towards[origin], **removed)
        dest = next((n for n, _ in downs if n in reach), None)
        if dest is not None:
            pairs.append((origin, dest, dist_before))
    return pairs


def _upstream_stage(store, D_major, D_all, states, closed_edge: EdgeKey, stretch: List[EdgeKey],
                    shortfall: float, k: int) -> Optional[dict]:
    """Divert `shortfall` veh/h earlier on the main road, onto other main roads.

    Candidate split points are junctions 300 m - 2 km back along the road the
    traffic arrives on; going straight on is not allowed there, so the
    diverted traffic really leaves at the split. Rejoin points are junctions
    after the block along the road it continues on. The pair whose detours
    can absorb the most traffic wins (nearest splits are tried first).
    """
    u, v = stretch[0][0], stretch[-1][1]
    inside = [n for e in stretch for n in e[:2]]
    chain = main_road_chain(store, u, True, UPSTREAM_MAX_M, came_from=v, avoid=inside)
    # the node after each chain node, heading towards the block, names the road drivers are on
    towards = {n: (chain[i - 1][0] if i else u) for i, (n, _) in enumerate(chain)}
    ups = [(n, d) for n, d in chain if d >= UPSTREAM_MIN_M and _degree(store, n) >= 3]
    # rejoin points must really be past the block, not further back on the same road
    behind = {n for n, _ in chain} | {u}
    downs = [(v, 0.0)] + [(n, d) for n, d in main_road_chain(store, v, False, UPSTREAM_MAX_M, came_from=u, avoid=inside)
                          if n not in behind]

    best = None
    for graph in (D_major, D_all):
        for origin, dest, dist_before in _upstream_pairs(graph, ups, downs, towards)[:UPSTREAM_TRIES]:
            removed = _without_straight_on(graph, origin, towards[origin])
            try:
                detours = penalty_detours(graph, states, origin, dest, k=k)
            finally:
                if removed is not None:
                    graph.add_edge(origin, towards[origin], **removed)
            if not detours:
                continue
            room = absorbable_vph(detours, states, origin, dest)
            if best is None or room > best[0]:
                best = (room, origin, dest, dist_before, detours)
            if room >= shortfall:
                break
        if best and best[0] > 1:
            break               # main roads were enough; don't fall back to side streets
    if best is None or best[0] <= 1:
        return None

    room, origin, dest, dist_before, detours = best
    amount = min(shortfall, room)
    res = assign([ODDemand(origin, dest, amount, detours)], states, kind="system")
    lat, lon = store.node_latlon(origin)
    arriving_on = store.road_name(origin, towards[origin], default="the main road")
    return {
        "split_node": origin,
        "lat": lat,
        "lon": lon,
        "distance_before_m": round(dist_before),
        "arriving_on": arriving_on,
        "diverted_vph": round(amount, 1),
        "detours": [
            _detour_view(store, states, d, res.path_flows[0][j], res.shares(0)[j], res.edge_flows,
                         skip_onto=[road_label(store, closed_edge)])
            for j, d in enumerate(detours)
        ],
        "_result": res,
    }


# ------------------------------------------------------------------ output helpers

def _detour_view(store: GraphStore, states: Dict[EdgeKey, EdgeState], detour: Detour, flow: float,
                 share: float, extra: Dict[EdgeKey, float], skip_onto: Sequence[str] = ()) -> dict:
    loaded = sum(states[e].time_at(extra.get(e, 0.0)) for e in detour.edges)
    worst_vc = max((states[e].base_flow + extra.get(e, 0.0)) / states[e].capacity for e in detour.edges)
    roads = []
    for a, b, _ in detour.edges:
        name = store.road_name(a, b, default="")
        if name and (not roads or roads[-1] != name):
            roads.append(name)
    return {
        "coordinates": store.path_coords(detour.nodes),
        "edges": [list(e) for e in detour.edges],
        "share": round(share, 3),
        "flow_vph": round(flow, 1),
        "length_m": round(detour.length_m, 1),
        "free_flow_time_s": round(detour.free_flow_time_s, 1),
        "loaded_time_s": round(loaded, 1),
        "max_vc": round(worst_vc, 2),
        "roads": roads,
        "split_node": detour.nodes[0],
        "rejoin_node": detour.nodes[-1],
        "turns": [
            {"node": n, "lat": store.node_latlon(n)[0], "lon": store.node_latlon(n)[1], "onto": onto}
            for n, onto in real_turns(store, detour.nodes, skip_onto)
        ],
    }


def _summary(states, result: AssignmentResult) -> dict:
    over_limit = 0
    worst = 0.0
    for e, add in result.edge_flows.items():
        if add <= 0:
            continue
        st = states[e]
        after = (st.base_flow + add) / st.capacity
        worst = max(worst, after)
        if st.base_flow / st.capacity <= ACCEPTABLE_VC < after:
            over_limit += 1
    return {
        "added_vehicle_hours": round(added_vehicle_hours(states, result.edge_flows), 2),
        "roads_over_limit": over_limit,
        "worst_vc": round(worst, 2),
    }


# ------------------------------------------------------------------ main entry point

def plan_diversion(
    store: GraphStore,
    target: LatLon,
    other_incidents: Sequence[LatLon] = (),
    traffic=None,
    when=None,
    k: int = 3,
    radius_m: Optional[float] = None,
    closure: str = "full",
) -> dict:
    """closure: "full" (road shut) or "partial" (one lane blocked)."""
    t0 = time.monotonic()
    radius = radius_m or settings.local_radius_m

    blocked = store.incident_block(*target) | store.block_points(other_incidents)
    local = store.edges_within(*target, radius)
    states = edge_states(store, local, traffic, when)
    if traffic is None:
        for st in states.values():
            st.base_flow = DEFAULT_VC * st.capacity
    D = simple_routing_graph(local, states, blocked)

    # how much traffic has to leave each closed direction
    directions_blocked = _closed_directions(store, target)
    closed = [e for e, _ in directions_blocked]
    stretches = [st for _, st in directions_blocked]
    ends = [(st[0][0], st[-1][1]) for st in stretches]
    totals, passing, need = [], [], []
    for e in closed:
        total = _demand(states.get(e))
        lanes = lanes_per_direction(store.G.edges[e])
        through = min(total, passing_capacity(states.get(e), lanes, closure))
        totals.append(total)
        passing.append(through)
        need.append(total - through if total - through >= MIN_DEMAND_VPH else 0.0)

    if not any(need):
        return _no_diversion(store, target, closed, totals, passing, closure, traffic, radius, t0)

    # local stage
    demands: List[ODDemand] = []
    for (u, v), n in zip(ends, need):
        detours = _detours_for(D, states, u, v, k) if n else []
        local_vph = 0.0
        if detours:
            room = absorbable_vph(detours, states, detours[0].nodes[0], detours[0].nodes[-1])
            local_vph = min(n, room)
        demands.append(ODDemand(u, v, local_vph, detours))

    if not any(d.detours for d in demands):
        return {
            "status": "gridlock",
            "message": "No detour found inside the planning area.",
            "closed_road": road_label(store, closed[0]) if closed else None,
        }

    system = assign(demands, states, kind="system")
    user = assign(demands, states, kind="user")
    naive = all_on_fastest(demands)

    # upstream stage, only where the side streets weren't enough
    shortfalls = [n - od.demand_vph for n, od in zip(need, demands)]
    upstream_plans: List[Optional[dict]] = [None] * len(closed)
    if any(s >= UPSTREAM_MIN_VPH for s in shortfalls):
        # splits are at most 2 km out; 1 km more leaves room for routes around them
        wide = store.edges_within(*target, max(radius, UPSTREAM_MAX_M + UPSTREAM_MARGIN_M))
        missing = [e for e in wide if e not in states]
        more = edge_states(store, missing, traffic, when, live_limit=10)
        if traffic is None:
            for st in more.values():
                st.base_flow = DEFAULT_VC * st.capacity
        wide_states = _with_extra_load({**states, **more}, system.edge_flows)
        D_all = simple_routing_graph(wide, wide_states, blocked)
        major = [(a, b) for a, b, key in D_all.edges(data="key") if _rank(store.G.edges[a, b, key]) >= ROAD_RANK["tertiary"]]
        D_major = nx.DiGraph(D_all.edge_subgraph(major))       # a copy: views are slow to search
        for i, e in enumerate(closed):
            if shortfalls[i] >= UPSTREAM_MIN_VPH:
                up = _upstream_stage(store, D_major, D_all, wide_states, e, stretches[i], shortfalls[i], k)
                if up and up["diverted_vph"] >= UPSTREAM_MIN_VPH:
                    upstream_plans[i] = up

    directions = []
    for i, (e, od) in enumerate(zip(closed, demands)):
        shares = system.shares(i)
        up = upstream_plans[i]
        up_vph = up["diverted_vph"] if up else 0.0
        if up:
            up.pop("_result", None)
        directions.append({
            "closed_edge": list(e),
            "closed_stretch": [list(x) for x in stretches[i]],
            "closed_coordinates": store.path_coords([stretches[i][0][0]] + [x[1] for x in stretches[i]]),
            "closed_length_m": round(sum(store.G.edges[x].get("length", 0.0) for x in stretches[i])),
            "closed_lanes": lanes_per_direction(store.G.edges[e]),
            "closed_road": road_label(store, e),
            "demand_vph": round(totals[i], 1),
            "passing_vph": round(passing[i], 1),
            "to_divert_vph": round(need[i], 1),
            "diverted_locally_vph": round(od.demand_vph, 1),
            "diverted_upstream_vph": round(up_vph, 1),
            "unplaced_vph": round(max(0.0, need[i] - od.demand_vph - up_vph), 1),
            "detours": [
                _detour_view(store, states, d, system.path_flows[i][j], shares[j], system.edge_flows,
                             skip_onto=[road_label(store, e)])
                for j, d in enumerate(od.detours)
            ],
            "upstream": up,
        })

    naive_s, system_s, user_s = _summary(states, naive), _summary(states, system), _summary(states, user)
    saved = naive_s["added_vehicle_hours"] - system_s["added_vehicle_hours"]
    return {
        "status": "success",
        "diversion_needed": True,
        "closure": closure,
        "incident": {"lat": target[0], "lon": target[1]},
        "directions": directions,
        "comparison": {
            "scope": "local detours only, for the traffic they can absorb",
            "reroutz": system_s,
            "naive_shortest_path": naive_s,
            "uncoordinated_drivers": user_s,
            "vehicle_hours_saved_vs_naive": round(saved, 2),
        },
        "capacity_note": _capacity_note(directions),
        "solver": {"iterations": system.iterations, "relative_gap": round(system.relative_gap, 6)},
        "traffic_source": "none (default load)" if traffic is None else traffic.mode,
        "planning_radius_m": radius,
        "compute_ms": round((time.monotonic() - t0) * 1000),
    }


def _no_diversion(store, target, closed, totals, passing, closure, traffic, radius, t0) -> dict:
    """One lane blocked and the rest of the road copes: manage the merge, no detours."""
    directions = [{
        "closed_edge": list(e),
        "closed_lanes": lanes_per_direction(store.G.edges[e]),
        "closed_road": road_label(store, e),
        "demand_vph": round(t, 1),
        "passing_vph": round(p, 1),
        "to_divert_vph": 0.0,
        "diverted_locally_vph": 0.0,
        "diverted_upstream_vph": 0.0,
        "unplaced_vph": 0.0,
        "detours": [],
        "upstream": None,
    } for e, t, p in zip(closed, totals, passing)]
    return {
        "status": "success",
        "diversion_needed": False,
        "closure": closure,
        "incident": {"lat": target[0], "lon": target[1]},
        "directions": directions,
        "comparison": None,
        "capacity_note": None,
        "message": "The open lanes can carry today's traffic, so no diversion is needed.",
        "traffic_source": "none (default load)" if traffic is None else traffic.mode,
        "planning_radius_m": radius,
        "compute_ms": round((time.monotonic() - t0) * 1000),
    }


def _flow(vph: float) -> str:
    step = 10 if vph < 1000 else 50
    return f"{int(round(vph / step) * step):,}"


def _capacity_note(directions: List[dict]) -> Optional[str]:
    total = sum(d["to_divert_vph"] for d in directions)
    local = sum(d["diverted_locally_vph"] for d in directions)
    upstream = sum(d["diverted_upstream_vph"] for d in directions)
    left = sum(d["unplaced_vph"] for d in directions)
    if total - local <= 1:
        return None
    parts = [f"Nearby side streets can take about {_flow(local)} of the {_flow(total)} vehicles an hour "
             "that need to leave."]
    for d in directions:
        up = d.get("upstream")
        if up:
            parts.append(
                f"About {_flow(up['diverted_vph'])} are sent off earlier, on {up['arriving_on']} "
                f"{up['distance_before_m'] / 1000:.1f} km before the incident."
            )
    if left > 1:
        parts.append(f"About {_flow(left)} have nowhere to go and will queue: warn drivers further out.")
    elif upstream > 0:
        parts.append("Everything has a route.")
    return " ".join(parts)
