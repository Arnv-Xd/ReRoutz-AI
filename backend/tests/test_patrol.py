import itertools
import random

import numpy as np

from conftest import latlon
from reroutz.graph.patrol import nearest_neighbour, plan_patrol, route_cost, two_opt


def line_matrix(positions):
    p = np.array(positions, dtype=float)
    return np.abs(p[:, None] - p[None, :])


def brute_force(cost):
    n = cost.shape[0]
    best = min(itertools.permutations(range(1, n)), key=lambda rest: route_cost((0, *rest), cost))
    return route_cost((0, *best), cost)


def test_two_opt_fixes_a_bad_greedy_choice():
    # stops on a straight road; greedy goes to 1, back to -1.5, then all the way to 4
    cost = line_matrix([0, 1, -1.5, 4])
    greedy = nearest_neighbour(cost)
    assert greedy == [0, 1, 2, 3]
    assert route_cost(greedy, cost) == 9.0

    improved = two_opt(greedy, cost)
    assert improved == [0, 2, 1, 3]
    assert route_cost(improved, cost) == 7.0 == brute_force(cost)


def test_two_opt_never_worse_than_greedy_on_random_asymmetric_costs():
    rng = random.Random(7)
    for _ in range(50):
        n = rng.randint(4, 8)
        cost = np.array([[0 if i == j else rng.uniform(1, 100) for j in range(n)] for i in range(n)])
        greedy = nearest_neighbour(cost)
        improved = two_opt(greedy, cost)
        assert sorted(improved) == list(range(n))
        assert improved[0] == 0
        assert route_cost(improved, cost) <= route_cost(greedy, cost) + 1e-9
        assert route_cost(improved, cost) >= brute_force(cost) - 1e-9


def test_plan_patrol_on_grid(store):
    stops = [latlon(0, 0), latlon(4, 4), latlon(0, 4), latlon(4, 0), latlon(2, 2)]
    result = plan_patrol(store, stops)
    assert result["status"] == "success"
    assert result["order"][0] == 0
    assert sorted(result["order"]) == list(range(len(stops)))
    assert result["total_travel_time_s"] <= result["greedy_travel_time_s"]
    assert result["route_coordinates"][0] == list(latlon(0, 0))


def test_single_stop_and_limits(store):
    assert plan_patrol(store, [latlon(1, 1)])["order"] == [0]
    assert plan_patrol(store, [])["status"] == "error"
    assert plan_patrol(store, [latlon(0, 0)] * 30)["status"] == "error"
