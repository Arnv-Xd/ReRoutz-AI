import sys
from pathlib import Path

import networkx as nx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from reroutz.graph.store import GraphStore  # noqa: E402

LAT0, LON0 = 12.97, 77.59
STEP = 0.001  # ~110 m between neighbouring junctions


def node_id(row: int, col: int) -> int:
    return row * 100 + col


def make_grid(rows: int = 5, cols: int = 5, speed_kph: float = 36.0, lanes: int = 1) -> nx.MultiDiGraph:
    """Two-way street grid with the attributes OSMnx would give us."""
    G = nx.MultiDiGraph()
    for r in range(rows):
        for c in range(cols):
            G.add_node(node_id(r, c), y=LAT0 + r * STEP, x=LON0 + c * STEP)

    def add(a, b):
        length = 110.0
        tt = length / (speed_kph / 3.6)
        for u, v in ((a, b), (b, a)):
            G.add_edge(u, v, length=length, travel_time=tt, speed_kph=speed_kph,
                       lanes=str(lanes), highway="residential", name=f"road {u}-{v}")

    for r in range(rows):
        for c in range(cols):
            if c + 1 < cols:
                add(node_id(r, c), node_id(r, c + 1))
            if r + 1 < rows:
                add(node_id(r, c), node_id(r + 1, c))
    return G


def latlon(row: int, col: int):
    return LAT0 + row * STEP, LON0 + col * STEP


def between(a, b):
    """Midpoint of the road between two grid junctions, e.g. between((0, 2), (0, 3))."""
    (lat1, lon1), (lat2, lon2) = latlon(*a), latlon(*b)
    return (lat1 + lat2) / 2, (lon1 + lon2) / 2


@pytest.fixture
def grid():
    return make_grid()


@pytest.fixture
def store(grid):
    return GraphStore(grid)
