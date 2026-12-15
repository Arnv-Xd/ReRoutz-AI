"""
Incident clearance time as a discrete-time survival model.

Time is cut into intervals (0-15 min, 15-30 min, ...). Each incident becomes
one row per interval it was still going at the start of, labelled 1 in the
interval where it ended and 0 otherwise. A censored incident only gets rows
for the intervals we actually saw it survive, so "still active" never gets
mistaken for "ended". A gradient boosted classifier then learns the hazard
h(interval | features) = P(ends in this interval | still going).

Survival curve:  S(t_k) = prod_{j<=k} (1 - h_j)
Median clearance = first interval end where S drops to 0.5 or below.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

from .clearance_data import CATEGORICAL, FEATURES, MAX_MINUTES, category_levels, encode

# interval edges in minutes; the last interval runs to MAX_MINUTES
EDGES = [0, 15, 30, 45, 60, 90, 120, 180, 240, 360, 480, 720, 1440, 2880, 4320, MAX_MINUTES]


def interval_index(minutes: np.ndarray) -> np.ndarray:
    """Index of the interval a duration falls in (0-based)."""
    idx = np.searchsorted(EDGES, minutes, side="left") - 1
    return np.clip(idx, 0, len(EDGES) - 2)


def expand(X: pd.DataFrame, minutes: np.ndarray, observed: np.ndarray):
    """Person-period table: one row per (incident, interval it was at risk in)."""
    last = interval_index(minutes)
    reps = last + 1
    rows = X.loc[X.index.repeat(reps)].reset_index(drop=True)
    period = np.concatenate([np.arange(r) for r in reps])
    label = np.zeros(len(rows), dtype=int)
    ends = np.cumsum(reps) - 1
    label[ends] = observed
    rows = rows.assign(period=period)
    return rows, label


@dataclass
class ClearanceModel:
    levels: Dict[str, List[str]] = field(default_factory=dict)
    clf: Optional[HistGradientBoostingClassifier] = None

    def fit(self, X: pd.DataFrame, minutes: np.ndarray, observed: np.ndarray, seed: int = 0) -> "ClearanceModel":
        self.levels = category_levels(X)
        rows, label = expand(encode(X, self.levels), minutes, observed)
        categorical = [rows.columns.get_loc(c) for c in CATEGORICAL]
        self.clf = HistGradientBoostingClassifier(
            max_iter=300,
            learning_rate=0.05,
            max_leaf_nodes=31,
            min_samples_leaf=40,
            l2_regularization=1.0,
            categorical_features=categorical,
            random_state=seed,
        )
        self.clf.fit(rows, label)
        return self

    def hazards(self, X: pd.DataFrame) -> np.ndarray:
        """(n incidents, n intervals) matrix of hazards."""
        enc = encode(X[FEATURES], self.levels).reset_index(drop=True)
        n, k = len(enc), len(EDGES) - 1
        grid = enc.loc[enc.index.repeat(k)].reset_index(drop=True)
        grid["period"] = np.tile(np.arange(k), n)
        h = self.clf.predict_proba(grid)[:, 1].reshape(n, k)
        return np.clip(h, 1e-6, 1 - 1e-6)

    def survival(self, X: pd.DataFrame) -> np.ndarray:
        """S(t) at the end of every interval."""
        return np.cumprod(1.0 - self.hazards(X), axis=1)

    @staticmethod
    def quantile_minutes(surv: np.ndarray, q: float) -> np.ndarray:
        """Time by which a share q of incidents like this have cleared (S <= 1 - q).

        Interpolates linearly inside the interval where S crosses the level,
        instead of rounding up to the interval's end.
        """
        level = 1.0 - q
        edges = np.asarray(EDGES, dtype=float)
        prev = np.hstack([np.ones((surv.shape[0], 1)), surv[:, :-1]])
        crossed = surv <= level
        k = np.where(crossed.any(axis=1), crossed.argmax(axis=1), surv.shape[1] - 1)
        rows = np.arange(surv.shape[0])
        s_before, s_after = prev[rows, k], surv[rows, k]
        frac = np.clip((s_before - level) / np.maximum(s_before - s_after, 1e-12), 0.0, 1.0)
        out = edges[k] + frac * (edges[k + 1] - edges[k])
        return np.where(crossed.any(axis=1), out, edges[-1])

    @staticmethod
    def restricted_mean(surv: np.ndarray) -> np.ndarray:
        """Expected minutes until clearance, capped at a week (area under S)."""
        widths = np.diff(EDGES)
        before = np.hstack([np.ones((surv.shape[0], 1)), surv[:, :-1]])
        return ((before + surv) / 2 * widths).sum(axis=1)

    def predict(self, X: pd.DataFrame) -> pd.DataFrame:
        s = self.survival(X)
        return pd.DataFrame({
            "median_min": self.quantile_minutes(s, 0.5),
            "p90_min": self.quantile_minutes(s, 0.9),
            "expected_min": self.restricted_mean(s),
            "p_cleared_1h": 1.0 - s[:, EDGES.index(60) - 1],
        }, index=X.index)

    def save(self, path: Path | str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"levels": self.levels, "clf": self.clf, "edges": EDGES}, path)

    @classmethod
    def load(cls, path: Path | str) -> "ClearanceModel":
        blob = joblib.load(path)
        if blob.get("edges") != EDGES:
            raise ValueError("model was trained with different time intervals, retrain it")
        return cls(levels=blob["levels"], clf=blob["clf"])


# ----------------------------------------------------------------- baseline + metrics

class KaplanMeierByCause:
    """Baseline: Kaplan-Meier median per incident cause (no other features)."""

    def fit(self, X: pd.DataFrame, minutes: np.ndarray, observed: np.ndarray) -> "KaplanMeierByCause":
        self.medians: Dict[str, float] = {}
        frame = pd.DataFrame({"cause": X["event_cause"].to_numpy(), "t": minutes, "e": observed})
        self.overall = kaplan_meier_median(minutes, observed)
        for cause, g in frame.groupby("cause"):
            if len(g) >= 15:
                self.medians[cause] = kaplan_meier_median(g["t"].to_numpy(), g["e"].to_numpy())
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return X["event_cause"].map(self.medians).fillna(self.overall).to_numpy(float)


def kaplan_meier_median(t: np.ndarray, e: np.ndarray) -> float:
    order = np.argsort(t)
    t, e = t[order], e[order]
    at_risk = len(t)
    s = 1.0
    for time in np.unique(t):
        here = t == time
        deaths = e[here].sum()
        if deaths:
            s *= 1.0 - deaths / at_risk
            if s <= 0.5:
                return float(time)
        at_risk -= here.sum()
    return float(t.max())


def concordance_index(minutes: np.ndarray, observed: np.ndarray, predicted: np.ndarray) -> float:
    """Harrell's C: how often the incident predicted to clear first really did.

    0.5 is random ordering, 1.0 is perfect. Pairs where the earlier time is
    censored are skipped because we don't know which ended first.
    """
    t, e, p = map(np.asarray, (minutes, observed, predicted))
    order = np.argsort(t)
    t, e, p = t[order], e[order], p[order]
    concordant = ties = total = 0.0
    for i in range(len(t)):
        if not e[i]:
            continue
        later = t[i + 1:] > t[i]
        if not later.any():
            continue
        pj = p[i + 1:][later]
        total += len(pj)
        concordant += (pj > p[i]).sum()
        ties += (pj == p[i]).sum()
    return float((concordant + 0.5 * ties) / total) if total else float("nan")
