"""Small geometry helpers shared by the API and the simulation tools."""

from __future__ import annotations

import math


def bbox(lat: float, lon: float, radius_m: float):
    """(south, west, north, east) of a square around a point."""
    dlat = radius_m / 110_574.0
    dlon = radius_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon
