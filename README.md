# ReRoutz AI

**Capacity-aware traffic diversion and police deployment planning for Bengaluru.**

When a road is blocked, the usual answer is "send everyone down the shortest
detour", which often jams the detour too. ReRoutz splits the diverted traffic
across several detours according to road capacity and live congestion, works
out how many officers and barricades that plan needs and where, sends them
from the nearest traffic police stations, and estimates how long the
disruption will last. A SUMO simulation of real Bengaluru roads measures how
much delay this saves compared with simpler strategies.

It is a planning tool for a traffic control room: it suggests, a person decides.

---

## Contents

- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [Results so far](#results-so-far)
- [Getting started](#getting-started)
- [Running the simulation](#running-the-simulation)
- [API reference](#api-reference)
- [Project structure](#project-structure)
- [Limitations](#limitations)

---

## What it does

| | |
|---|---|
| **Response plan** | One click on an incident gives detours with the share of traffic each should take, the expected clearance time, and a deployment order (posts, officers, barricades, which station sends whom, arrival times). |
| **Capacity-aware diversion** | Diverted traffic is split across 2–5 genuinely different detours with the Frank–Wolfe algorithm, minimising the total delay added for everyone, including traffic already on those roads. |
| **Comparison built in** | Every plan is compared with "everyone takes the shortest detour" and with "drivers choose for themselves", in added vehicle-hours. |
| **Live traffic** | TomTom Traffic Flow speeds per road (free tier), cached, budgeted and with a circuit breaker. Without a key it runs on a clearly labelled simulated traffic model. |
| **Clearance-time prediction** | A survival model trained on 8,000+ real Bengaluru incidents predicts the median and 90th-percentile time to clear. |
| **Deployment from the plan** | Officers are placed where the plan needs them (incident site, diversion starts, upstream splits, real turns), in numbers that scale with the traffic each post handles, and assigned from 54 traffic police stations with the Hungarian algorithm: the station responsible for the area leads and staffs the site and diversion points first, neighbours only fill the gap (usually at turns), and each post gets one station's team where possible. Every officer comes with a reason. |
| **Live updates** | Incidents from the TomTom incident feed are imported automatically and pushed to every open browser over WebSockets. |
| **Patrol routing** | Visiting order for several incidents: nearest-neighbour start, improved with 2-opt on real road travel times. |
| **Simulation** | Scripts that build a SUMO model of a Bengaluru corridor, calibrate demand, inject incidents and compare four strategies with paired statistics. |

## How it works

```
 TomTom flow / incidents ─┐
 Operator & feed incidents ├─► Traffic service ─► Capacity model (BPR) ─┐
 OSM road graph ──────────┘                                            │
                                                                       ▼
 Incident history ─► Clearance model ──────────────► Diversion optimiser (Frank–Wolfe)
                                                                       │
                                     Police stations ─► Deployment planner (Hungarian)
                                                                       │
                                     React control room ◄── FastAPI + WebSockets
                                                                       │
                                     SUMO digital twin ◄── same optimiser, measured traffic
```

**1. Road graph.** The OpenStreetMap drive network (~12 km around the centre)
is loaded once and frozen. Requests never modify it: closures are passed as
sets of blocked edges and routing uses a weight function that skips them, so
concurrent requests can't interfere. Nearest-road lookups use a KD-tree.

**2. Capacity and congestion.** Each road gets a capacity from its OSM class
and lane count. Travel time follows the BPR curve

```
t(x) = t0 · (1 + α · (x / c)^4)
```

with α = 1.0 (a road at capacity takes twice its free-flow time; the classic
highway value 0.15 makes every slow Bengaluru road look over capacity). Run
backwards, the curve turns a live speed reading into an estimate of how much
traffic is already on the road, capped at capacity: slower than that means a
queue, not more cars.

**3. Candidate detours.** Yen's k-shortest paths around the closed road,
keeping only routes that overlap less than 70% with each other and are at
most 3× slower than the best.

**4. How much has to move.** A full closure diverts everything. With one lane
blocked, the open lanes still carry their share of capacity (or about 40% on a
single-lane carriageway, as vehicles squeeze past), and only the excess is
diverted. A breakdown at 3 AM usually needs no diversion at all.

**5. How much fits locally.** Side streets can only take their spare room.
A max-flow over the detours' roads (each allowed up to 1.2× capacity during
an incident) gives how much diverted traffic the local network can absorb.

**6. Upstream diversion.** What the side streets can't take is sent away
earlier. The planner follows the road the traffic arrives on backwards
(keeping to the biggest, straightest road, and stopping if it curves back
towards the block), takes junctions 300 m–2 km before the block as split
points and junctions past the block as rejoin points, and searches main roads
(tertiary and above) between them, with the local detours' traffic already
counted as load. Going straight on is not allowed at the split, so the
diverted traffic really leaves there. Routes are found with the penalty
method (fastest route, make its roads costlier, search again), which needs a
handful of Dijkstra searches instead of the thousands Yen's algorithm needs
on a 3 km graph; a whole plan takes 0.5–1.5 s on the city graph. Upstream
diversions under 100 veh/h are dropped (a post 1 km back isn't worth an
officer for that). Whatever still doesn't fit is reported as a queue, with a
note to warn drivers further out.

**7. Splitting the traffic.** Frank–Wolfe on the candidate paths. The system
optimum (what ReRoutz recommends) prices every road at its *marginal* cost,
the extra delay one more car causes to everyone on it. The user equilibrium
(every driver for themselves) is solved too, for comparison. Tests check the
textbook conditions: equal travel times on used routes at user equilibrium,
equal marginal costs at the system optimum.

**8. Clearance time.** A discrete-time survival model (gradient-boosted
hazard per time interval). Incidents that were still open count as "lasted at
least this long" instead of getting an invented end time. Two things were
learned from the data and are written into the code:

- 3,957 records (48%) were **closed by a system timeout**, not by an officer:
  no close time, no `closed_by_id`, and 95% of them close 2–3 hours after the
  start whatever the cause. They are excluded; with them, breakdowns looked
  like 2.5 hours instead of ~40 minutes.
- **Location features made predictions worse** on a time-based split
  (patterns from older months didn't carry over), so the model uses cause,
  type, priority, vehicle, closure, time of day and description keywords.

**9. Deployment.** Rules applied to the plan, scaled by the traffic each post
handles, assuming one officer can steer about 700 veh/h through a junction:

| Post | Officers | Barricades / signs |
|---|---|---|
| Incident site | 2, +1 for high priority, +1 to run the merge when over 600 veh/h still pass a blocked lane | full closure: 1 per closed lane; one lane blocked: 2 per direction (taper) |
| Diversion start | 1 per 700 veh/h turned (1–3), +1 if the detours are already congested | closed lanes + 1 (or 1 when partly open), and a sign |
| Upstream split | 1 per 700 veh/h sent away early (1–3) | 2 to channel the lane, and an advance warning sign |
| Turns | the first turn of a local or upstream route with 200+ veh/h, later turns with 300+ veh/h, at most 6 per direction; 1 per 700 veh/h (1–2); quieter turns get a sign | – |
| Quieter turns | none | a diversion sign |

A *turn* is what a navigation app would announce: a move onto a road with a
different name where the heading changes by 40° or more, measured over about
80 m either side. Slip roads and short unnamed connectors count as part of the
road they lead onto, so a flyover turning into an underpass, a road bending,
or the kinks of a big junction are not turns.

So a one-lane breakdown at night gets a site team of two or three, while a
full closure of an arterial at peak gets a diversion start, an upstream split
and turn posts. Officers are assigned from stations by minimum total travel
time. These are explicit rules rather than a trained head-count model because
no record of real deployments exists.

**10. Duration decides the commitment (predict, then optimise).** The
clearance model predicts a whole survival curve, S(t) = the chance the road
is still blocked after t minutes, and the plan uses it three ways:

- *Is a post worth setting up?* A post is ready when its last officer
  arrives plus 5 minutes of setup. If S(ready) is below 50%, the incident
  will probably be over first, so the post is skipped, together with the
  turns and signs that only serve it. The incident site is always staffed.
- *Relief shifts.* If S(4 h) is at least 25%, the plan asks for relief for
  every officer.
- *Expected impact.* Vehicles rerouted, vehicles with no route, vehicle-hours
  saved and officer-hours, each a per-hour figure times the expected blocked
  time over the next 12 hours (the area under S).

For an incident that is already in progress the curve is conditioned on how
long it has lasted, S(a + t) / S(a); start times more than 12 hours old are
treated as replays of past incidents.

What this changes in practice, on the Bengaluru data: even the shortest
incident types (breakdowns, accidents; median about 40 minutes) have a
70–75% chance of still blocking the road after 20 minutes, so posts near
the incident are almost always worth it, and skipping mostly applies to far
posts and late in an incident. The bigger difference is in sizing: on the
same road, a breakdown comes to about 10 officer-hours and no relief, a
fallen tree to about 60 officer-hours with a relief shift.

**Where machine learning is used, and where it isn't.** The model predicts
how long an incident will block the road, learned from real close times of
past incidents and checked on later incidents it never saw. Everything after
that (detours, the traffic split, posts, which station sends whom) is
optimisation and explicit rules, because there is no record of past
diversions or deployments to learn from.

## Results so far

**Clearance-time model**, on the newest 20% of incidents (time split; the
model never saw them):

| | Model | Kaplan–Meier by cause (baseline) |
|---|---|---|
| Ranking (C-index) | **0.696** | 0.679 |
| Ranking, incidents with a real close time | **0.649** | 0.624 |
| Median absolute error | **64 min** | 69 min |
| P90 coverage (ideal 0.90) | 0.93 | – |

Full numbers: `backend/model_artifacts/clearance/clearance_report.json`.

**Diversion optimiser on a synthetic test grid** (simulated evening peak):
the system-optimal split added 32 vehicle-hours of delay against 57 for the
shortest-detour plan, with no road above 1.2× capacity.

**SUMO microsimulation, Silk Board** (3×3 km of real roads, main roads at
about 47% of free-flow speed; 5 incident locations × 3 seeds × 4 strategies,
each incident blocking one road for 30 minutes):

| Strategy | Time lost, veh·h (mean ± 95% CI) | Beat naive (paired runs) |
|---|---|---|
| No diversion | 66.9 ± 10.4 | 8 of 15 |
| Naive (fastest free-flow detour) | 68.0 ± 13.6 | – |
| Live app (re-plans on current travel times) | 73.3 ± 19.1 | 9 of 15 |
| **ReRoutz** | **61.5 ± 15.0** | **9 of 15** |

ReRoutz had the lowest average delay, 10% below naive and 16% below the
live-app strategy, with a median paired saving of 4.4 veh·h against naive.
With 15 runs the difference is **not statistically significant** (Wilcoxon
signed-rank p = 0.28): runs vary a lot, and a few end in gridlock whatever
the strategy. Two other observations, also not significant: the live-app
strategy did worse than naive on average, which fits drivers herding onto
the same "fastest" detour; and at this congestion every diversion strategy
had more vehicles teleported out of gridlock (35–48 per run) than no
diversion (13). SUMO rejected 44 of 1,598 planned routes (2.8%), which fell
back to SUMO's own rerouting. More seeds and areas are needed for a firm
conclusion.

## Getting started

Requirements: Python 3.11+, Node.js 18+, Git LFS (the dataset and model files
are stored with LFS).

```bash
git lfs install
git clone https://github.com/Arnv-Xd/ReRoutz-AI.git
cd ReRoutz-AI/backend

python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # Linux / macOS
pip install -r requirements-dev.txt

copy .env.example .env            # Windows (cp on Linux/macOS); add a TomTom key if you have one
python train_clearance_model.py   # ~5 seconds
python app_integrated.py          # first start downloads the road graph (a few minutes)
```

The API runs at http://127.0.0.1:8000 (interactive docs at `/docs`).

```bash
cd ../frontend
npm install
npm run dev                       # http://localhost:5173
```

**Live traffic** needs a free TomTom key (developer.tomtom.com, no credit
card). Put it in `backend/.env` as `TOMTOM_API_KEY=...`. The header of the
app shows whether traffic is `live` or `simulated`.

**Tests:**

```bash
cd backend
python -m pytest tests -q
```

**Docker:** `docker compose up --build` (frontend on port 5173, backend on 8000).

## Running the simulation

Needs SUMO: `pip install -r requirements-sim.txt` (installs `eclipse-sumo`,
`traci` and `sumolib`).

```bash
cd backend

# 1. road network for a 3x3 km area around Silk Board (left-hand traffic)
python -m reroutz.sim.network --name silkboard --lat 12.9177 --lon 77.6233 --radius 1500

# 2. traffic demand, calibrated so main roads run at ~55% of free-flow speed (an evening peak)
python -m reroutz.sim.demand --name silkboard --calibrate --target-speed-ratio 0.55

# 3. experiment: 5 incident locations x 3 seeds x 4 strategies
python -m reroutz.sim.experiments --name silkboard --incidents 5 --seeds 3
```

Strategies compared on identical demand and seeds:

| Strategy | What happens to drivers heading for the blocked road |
|---|---|
| `none` | Nothing. They queue. |
| `naive` | Everyone gets the fastest free-flow detour (the original ReRoutz). |
| `live_app` | Each driver re-plans every minute on current travel times (navigation apps). |
| `reroutz` | Drivers are given detours so the split follows the optimised plan. |

The summary reports averages with 95% confidence intervals and **paired**
differences against `naive` (same incident, same seed). It also reports how
often SUMO rejected a planned route because a turn isn't allowed at a junction
(those vehicles fall back to SUMO's own rerouting and are counted).

## API reference

| Method | Endpoint | What it does |
|---|---|---|
| POST | `/plan-response` | Diversion plan + clearance estimate + deployment order for one incident |
| POST | `/plan-diversion` | Capacity-aware diversion plan with comparison |
| POST | `/predict-clearance` | Median / P90 clearance time and chance of clearing within an hour |
| GET | `/traffic/segment` | Live or simulated speed on the road nearest a point |
| GET | `/traffic/around` | Congestion on main roads around a point (map overlay) |
| WS | `/ws` | Live events: `incident_created`, `incident_resolved`, `plan_ready`, `feed_synced` |
| GET | `/get-dataset` | All incidents |
| POST | `/create-incident` | Add an incident |
| POST | `/resolve-incident/{id}` | Close an incident |
| POST | `/calculate-cluster-diversion` | Baseline: shortest-path detour per approach road |
| POST | `/calculate-route-diversion` | A→B route avoiding active incidents |
| POST | `/optimize-patrol-route` | Patrol order (nearest neighbour + 2-opt) |
| POST | `/predict-deployment`, `/predict-deployment-cluster` | Legacy RandomForest head-count model (trained on proxy labels, kept for comparison) |
| POST | `/similar-incidents` | TF-IDF search over past incidents |
| POST | `/plan-event` | Risk score for a planned event |
| GET | `/analytics-summary` | Charts for the analytics dashboard |
| GET | `/health` | What is loaded: graph, models, traffic mode, stations, TomTom calls today |

## Project structure

```
backend/
  app_integrated.py            FastAPI app and endpoints
  train_clearance_model.py     trains and evaluates the clearance model
  reroutz/
    config.py                  all settings (.env)
    geo.py
    graph/                     GraphStore, baseline diversion, patrol (2-opt)
    traffic/                   TomTom client, cache, simulated traffic, TrafficService
    storage/                   SQLite: incidents, traffic readings, plans
    optimizer/                 capacity (BPR), candidate detours, Frank-Wolfe, planner
    ml/                        clearance data preparation and survival model
    deploy/                    police stations, deployment planner
    realtime/                  WebSocket hub, TomTom incident feed
    sim/                       SUMO network, demand, runner, experiments
  tests/                       pytest suite (algorithms, storage, traffic, simulation logic)
  deployment_service.py        legacy RandomForest deployment model
frontend/
  src/App.jsx                  state and handlers
  src/components/              map, response plan panel, analytics, forms
```

## Limitations

- Per-lane capacities are planning assumptions by road class, not measured
  Bengaluru values; OSM lane tags are often missing.
- Only the diverted traffic is optimised; traffic already on the detour roads
  keeps its routes. The upstream stage diverts at one split point per
  direction; traffic arriving from side roads between that point and the block
  is handled by the local detours.
- The plan comparison (ReRoutz vs naive vs uncoordinated drivers) covers the
  local detours only.
- Inferring load from speed through the BPR curve is very sensitive near free
  flow, so small slowdowns can imply noticeable traffic.
- Simulated demand is random origin–destination traffic calibrated to one
  target speed, not real Bengaluru travel patterns. The simulation covers one
  area with 15 runs per strategy, too few to show a significant difference.
- Deployment rules (including 700 veh/h per officer) are assumptions that
  have not been validated by traffic police.
- Police station positions are the centre of each station's incident area,
  not the building address.
- TomTom's incident feed is thinner in India than in Europe; operator and
  citizen reports remain the main source.

