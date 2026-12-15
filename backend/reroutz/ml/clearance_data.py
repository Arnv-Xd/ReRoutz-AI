"""
Turning the raw incident table into (features, duration, observed) rows.

How the end of an incident is decided:
  1. closed_datetime or resolved_datetime              -> observed
  2. still open/active: we only know it lasted at least until its last
     update                                            -> censored
  3. status "closed" with no close time and no closed_by_id -> dropped.
     These were auto-closed by the system, not by an officer: 95% of them
     close 120-180 minutes after the start whatever the cause (a timeout),
     while human-closed breakdowns have a median of ~40 minutes. Their
     "duration" says nothing about when the road actually cleared.

Durations are capped at MAX_MINUTES; anything longer is treated as "at least
a week" (censored at the cap). Rows with an end before the start are dropped.

Location features (corridor, zone, police station, coordinates) were tried
and left out: on a time split they made the ranking worse, because location
patterns in older months didn't carry over to newer ones.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

import numpy as np
import pandas as pd

MAX_MINUTES = 7 * 24 * 60

CATEGORICAL = ["event_cause", "event_type", "priority", "veh_type"]
NUMERIC = ["hour", "weekday", "is_weekend", "is_peak", "road_closure", "desc_words"]
KEYWORDS = {
    "kw_breakdown": ("break", "breakdown"),
    "kw_accident": ("accident", "collision", "hit"),
    "kw_tree": ("tree",),
    "kw_water": ("water", "rain", "flood"),
    "kw_bus": ("bus", "bmtc", "ksrtc"),
    "kw_truck": ("truck", "lorry", "heavy"),
}
FEATURES = CATEGORICAL + NUMERIC + list(KEYWORDS)

PEAK_HOURS = {8, 9, 10, 11, 17, 18, 19, 20}


@dataclass
class SurvivalData:
    X: pd.DataFrame
    minutes: np.ndarray
    observed: np.ndarray       # 1 = end seen, 0 = censored
    exact_end: np.ndarray      # True when the end came from a closed/resolved timestamp
    start: pd.Series


def _ts(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df:
        return pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns, UTC]")
    return pd.to_datetime(df[col], errors="coerce", utc=True, format="mixed")


def _norm(series: pd.Series, default: str = "unknown") -> pd.Series:
    return series.fillna(default).astype(str).str.strip().str.lower().replace({"": default, "nan": default})


def build_features(df: pd.DataFrame, start: pd.Series) -> pd.DataFrame:
    """Features known when the incident is reported (nothing from the future)."""
    local = start.dt.tz_convert("Asia/Kolkata")
    X = pd.DataFrame(index=df.index)
    for col in CATEGORICAL:
        X[col] = _norm(df[col]) if col in df else "unknown"
    X["hour"] = local.dt.hour
    X["weekday"] = local.dt.weekday
    X["is_weekend"] = (X["weekday"] >= 5).astype(int)
    X["is_peak"] = X["hour"].isin(PEAK_HOURS).astype(int)
    closure = df.get("requires_road_closure", pd.Series(False, index=df.index))
    X["road_closure"] = closure.astype(str).str.lower().isin(["true", "1", "yes"]).astype(int)
    text = df.get("description", pd.Series("", index=df.index)).fillna("").astype(str).str.lower()
    X["desc_words"] = text.str.split().str.len().fillna(0)
    for name, words in KEYWORDS.items():
        X[name] = text.apply(lambda t, w=words: int(any(x in t for x in w)))
    return X[FEATURES]


def load_survival_data(df: pd.DataFrame) -> SurvivalData:
    start = _ts(df, "start_datetime")
    closed, resolved, modified = _ts(df, "closed_datetime"), _ts(df, "resolved_datetime"), _ts(df, "modified_datetime")
    status = _norm(df.get("status", pd.Series("unknown", index=df.index)))

    end = closed.fillna(resolved)
    exact_end = end.notna()
    finished = status.isin(["closed", "resolved"])
    auto_closed = finished & end.isna()
    observed = end.notna()
    end = end.fillna(modified)                       # censored: lasted at least until last update

    minutes = (end - start).dt.total_seconds() / 60.0
    keep = start.notna() & minutes.notna() & (minutes >= 0) & ~auto_closed
    minutes, observed, exact_end = minutes[keep], observed[keep], exact_end[keep]

    over = minutes > MAX_MINUTES
    observed = observed & ~over
    minutes = minutes.clip(upper=MAX_MINUTES).clip(lower=1.0)

    X = build_features(df.loc[keep], start[keep])
    return SurvivalData(
        X=X,
        minutes=minutes.to_numpy(float),
        observed=observed.to_numpy(int),
        exact_end=(exact_end & ~over).to_numpy(bool),
        start=start[keep],
    )


def actual_minutes(df: pd.DataFrame) -> pd.Series:
    """How long each past incident really took to clear, from its closed/resolved time.

    NaN where nobody recorded a close (still open, or auto-closed by the system).
    """
    start = _ts(df, "start_datetime")
    end = _ts(df, "closed_datetime").fillna(_ts(df, "resolved_datetime"))
    minutes = (end - start).dt.total_seconds() / 60.0
    return minutes.where(minutes >= 0)


def auto_closed_count(df: pd.DataFrame) -> int:
    closed, resolved = _ts(df, "closed_datetime"), _ts(df, "resolved_datetime")
    status = _norm(df.get("status", pd.Series("unknown", index=df.index)))
    return int((status.isin(["closed", "resolved"]) & closed.isna() & resolved.isna()).sum())


def describe(data: SurvivalData) -> dict:
    obs = data.minutes[data.observed == 1]
    return {
        "incidents": int(len(data.minutes)),
        "observed": int(data.observed.sum()),
        "censored": int((data.observed == 0).sum()),
        "observed_median_min": round(float(np.median(obs)), 1) if len(obs) else None,
    }


def category_levels(X: pd.DataFrame, min_count: int = 15) -> dict:
    """Categories frequent enough to learn from; the rest become 'other'."""
    levels = {}
    for col in CATEGORICAL:
        counts = X[col].value_counts()
        levels[col] = sorted(counts[counts >= min_count].index.tolist())
    return levels


def encode(X: pd.DataFrame, levels: dict) -> pd.DataFrame:
    out = X.copy()
    for col in CATEGORICAL:
        known: List[str] = levels[col]
        mapping = {v: i for i, v in enumerate(known)}
        out[col] = out[col].map(mapping).fillna(len(known)).astype(int)   # unseen -> "other"
    return out


def features_for(incident: dict) -> pd.DataFrame:
    """Feature row for a single live incident (dict with the dataset's column names)."""
    df = pd.DataFrame([incident])
    when = incident.get("start_datetime") or pd.Timestamp.now(tz="UTC")
    start = pd.to_datetime(pd.Series([when]), utc=True, errors="coerce").fillna(pd.Timestamp.now(tz="UTC"))
    return build_features(df, start)
