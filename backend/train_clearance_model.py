"""
Train and evaluate the incident clearance-time model.

    python train_clearance_model.py                    # uses Data/Dataset.csv
    python train_clearance_model.py --data other.csv

Evaluation uses a time split: the oldest 80% of incidents train the model and
the newest 20% test it, so the model never sees the future. After reporting,
the model is refit on all data and saved for the API.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from reroutz.ml.clearance_data import auto_closed_count, describe, load_survival_data
from reroutz.ml.clearance_model import ClearanceModel, KaplanMeierByCause, concordance_index

BASE = Path(__file__).resolve().parent
OUT_DIR = BASE / "model_artifacts" / "clearance"


def evaluate(model: ClearanceModel, baseline: KaplanMeierByCause, X, minutes, observed, exact) -> dict:
    """Ranking is scored on all test incidents (censoring-aware); errors only on
    incidents with a real closed/resolved timestamp, so no inferred end is graded."""
    pred = model.predict(X)
    base = baseline.predict(X)
    seen = exact
    actual = minutes[seen]

    def mae(p):
        return round(float(np.mean(np.abs(p[seen] - actual))), 1)

    def median_ae(p):
        return round(float(np.median(np.abs(p[seen] - actual))), 1)

    return {
        "c_index": {
            "model": round(concordance_index(minutes, observed, pred["expected_min"].to_numpy()), 4),
            "baseline_km_by_cause": round(concordance_index(minutes, observed, base), 4),
        },
        "c_index_exact_end_only": {
            "model": round(concordance_index(actual, np.ones_like(actual), pred["expected_min"].to_numpy()[seen]), 4),
            "baseline_km_by_cause": round(concordance_index(actual, np.ones_like(actual), base[seen]), 4),
        },
        "median_abs_error_min": {
            "model": median_ae(pred["median_min"].to_numpy()),
            "baseline_km_by_cause": median_ae(base),
        },
        "mean_abs_error_min": {
            "model": mae(pred["median_min"].to_numpy()),
            "baseline_km_by_cause": mae(base),
        },
        # share of test incidents that cleared before the predicted P90 (ideal ~0.9)
        "p90_coverage": round(float(np.mean(actual <= pred["p90_min"].to_numpy()[seen])), 3),
        "graded_incidents": int(seen.sum()),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(BASE / "Data" / "Dataset.csv"))
    ap.add_argument("--test-share", type=float, default=0.2)
    args = ap.parse_args()

    t0 = time.time()
    df = pd.read_csv(args.data, low_memory=False)
    data = load_survival_data(df)
    dropped = auto_closed_count(df)
    print("data:", describe(data), "| auto-closed rows dropped:", dropped)

    order = np.argsort(data.start.to_numpy())
    cut = int(len(order) * (1 - args.test_share))
    tr, te = order[:cut], order[cut:]
    X_tr, X_te = data.X.iloc[tr], data.X.iloc[te]

    model = ClearanceModel().fit(X_tr, data.minutes[tr], data.observed[tr])
    baseline = KaplanMeierByCause().fit(X_tr, data.minutes[tr], data.observed[tr])
    metrics = evaluate(model, baseline, X_te, data.minutes[te], data.observed[te], data.exact_end[te])
    print(json.dumps(metrics, indent=2))

    final = ClearanceModel().fit(data.X, data.minutes, data.observed)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    final.save(OUT_DIR / "clearance_model.joblib")

    report = {
        "data": {**describe(data), "auto_closed_dropped": dropped},
        "split": {
            "type": "time",
            "train": int(len(tr)),
            "test": int(len(te)),
            "test_starts": str(data.start.iloc[te].min()),
        },
        "test_metrics": metrics,
        "notes": [
            "Censored = still active at the last update, or longer than 7 days.",
            "Rows closed by the system timeout (no close time, no closed_by_id) are dropped.",
            "Errors are measured only on test incidents with a real closed/resolved timestamp.",
            "Location features were dropped: they lowered the C-index on the time split.",
            "The saved model is refit on all data after evaluation.",
        ],
        "train_seconds": round(time.time() - t0, 1),
    }
    (OUT_DIR / "clearance_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"saved model and report to {OUT_DIR}")


if __name__ == "__main__":
    main()
