"""Route surgery used by the ReRoutz strategy in the simulation (no SUMO needed here)."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Set


def splice_route(
    route: Sequence[str],
    position: int,
    closed: Set[str],
    detour: Sequence[str],
    start_of: Dict[str, object],
    end_of: Dict[str, object],
) -> Optional[List[str]]:
    """Swap the part of a route around a closed edge for a detour.

    The detour may begin a few junctions before the closed edge and rejoin a
    few junctions after it (diversions on one-way service roads have to). We
    cut the vehicle's route at the junction where the detour starts and where
    it ends.

    route      the vehicle's full route (SUMO edge ids)
    position   index of the edge the vehicle is on now
    start_of / end_of   edge id -> its start / end junction

    Returns the new route starting at the current edge, or None if this
    vehicle can't use the detour (closed edge not ahead, already past the
    split junction, or its route doesn't pass the split or rejoin junction).
    """
    ahead = list(route[position:])
    closed_at = next((i for i, e in enumerate(ahead) if e in closed), None)
    if closed_at is None or closed_at == 0 or not detour:
        return None

    split, rejoin = start_of.get(detour[0]), end_of.get(detour[-1])
    # leave the route at the last edge starting at the split junction, before the closure;
    # index 0 is the edge the vehicle is on, so it is too late to leave there
    cut = next((j for j in range(closed_at, 0, -1) if start_of.get(ahead[j]) == split), None)
    back = next((j for j in range(closed_at, len(ahead)) if end_of.get(ahead[j]) == rejoin), None)
    if cut is None or back is None:
        return None
    return ahead[:cut] + list(detour) + ahead[back + 1:]


def first_closed_ahead(route: Sequence[str], position: int, closed: Set[str]) -> Optional[str]:
    for edge in route[position:]:
        if edge in closed:
            return edge
    return None


class QuotaAllocator:
    """Hands out detours so the realised split follows the planned shares.

    Each new vehicle goes to the detour that is furthest below its target
    count, which keeps the split close to the plan even for small numbers.
    """

    def __init__(self, shares: Sequence[float]):
        total = sum(shares)
        self.shares = [s / total for s in shares] if total > 0 else [1.0 / len(shares)] * len(shares)
        self.counts = [0] * len(self.shares)

    def next(self) -> int:
        n = sum(self.counts) + 1
        deficit = [s * n - c for s, c in zip(self.shares, self.counts)]
        i = max(range(len(deficit)), key=deficit.__getitem__)
        self.counts[i] += 1
        return i
