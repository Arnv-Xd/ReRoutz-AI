"""
Traffic police station locations.

The incident dataset names the traffic police station responsible for every
incident (55 stations). We place each station at the median location of its
incidents. That is the centre of its jurisdiction rather than the building's
address, which is close enough for estimating travel times and is labelled
as approximate wherever it is shown.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List

import pandas as pd

MIN_INCIDENTS = 10


@dataclass(frozen=True)
class Station:
    name: str
    lat: float
    lon: float
    incidents: int
    officers_available: int


def stations_from_dataset(csv_path: Path | str, officers_per_station: int = 6) -> List[Station]:
    path = Path(csv_path)
    if not path.is_file():
        return []
    try:
        df = pd.read_csv(path, usecols=["police_station", "latitude", "longitude"], low_memory=False)
    except (ValueError, pd.errors.ParserError):
        return []       # not the incident dataset (e.g. a Git LFS pointer that wasn't pulled)
    df = df.dropna()
    df = df[df["police_station"].astype(str).str.strip() != ""]
    grouped = df.groupby("police_station").agg(
        lat=("latitude", "median"), lon=("longitude", "median"), incidents=("latitude", "size")
    )
    grouped = grouped[grouped["incidents"] >= MIN_INCIDENTS]
    return [
        Station(name=str(name), lat=float(r.lat), lon=float(r.lon), incidents=int(r.incidents),
                officers_available=officers_per_station)
        for name, r in grouped.sort_index().iterrows()
    ]
