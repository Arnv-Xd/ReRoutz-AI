import numpy as np
import pandas as pd
import pytest

from reroutz.ml.clearance_data import load_survival_data
from reroutz.ml.clearance_model import (
    EDGES, ClearanceModel, KaplanMeierByCause, concordance_index, expand, interval_index, kaplan_meier_median,
)


def synthetic_incidents(n=1500, seed=0):
    """Accidents clear in ~40 min, potholes take ~2 days; a share is still open (censored)."""
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2024-01-01", tz="UTC") + pd.to_timedelta(rng.integers(0, 60 * 24 * 60, n), unit="m")
    cause = rng.choice(["accident", "pot_holes"], size=n)
    minutes = np.where(cause == "accident", rng.gamma(4, 10, n), rng.gamma(4, 720, n))
    still_open = rng.random(n) < 0.15
    end = start + pd.to_timedelta(minutes, unit="m")
    return pd.DataFrame({
        "start_datetime": start.astype(str),
        "closed_datetime": np.where(still_open, None, end.astype(str)),
        "modified_datetime": np.where(still_open, (start + pd.to_timedelta(minutes / 3, unit="m")).astype(str), end.astype(str)),
        "status": np.where(still_open, "active", "closed"),
        "event_cause": cause,
        "event_type": "unplanned",
        "priority": "High",
        "veh_type": None,
        "requires_road_closure": False,
        "description": np.where(cause == "accident", "accident near signal", "big pot hole"),
    })


def test_censored_rows_are_kept_as_censored():
    data = load_survival_data(synthetic_incidents(300))
    raw = synthetic_incidents(300)
    assert data.observed.sum() == (raw["status"] == "closed").sum()
    assert data.exact_end.sum() == data.observed.sum()


def test_expand_person_period():
    X = pd.DataFrame({"a": [1, 2]})
    # 50 min ends in interval 3 (45-60); 20 min censored lives through interval 1 (15-30)
    rows, label = expand(X, np.array([50.0, 20.0]), np.array([1, 0]))
    assert list(rows["period"]) == [0, 1, 2, 3, 0, 1]
    assert list(label) == [0, 0, 0, 1, 0, 0]
    assert interval_index(np.array([0.5, 15.0, 15.1, 1e9])).tolist() == [0, 0, 1, len(EDGES) - 2]


def test_kaplan_meier_median():
    t = np.array([10, 20, 30, 40, 50.0])
    assert kaplan_meier_median(t, np.ones(5)) == 30
    # censoring the early ones pushes the median later
    assert kaplan_meier_median(t, np.array([0, 0, 1, 1, 1])) >= 40


def test_concordance_index():
    t = np.array([10, 20, 30, 40.0])
    e = np.ones(4)
    assert concordance_index(t, e, t) == 1.0
    assert concordance_index(t, e, -t) == 0.0
    assert concordance_index(t, e, np.ones(4)) == 0.5


def test_model_learns_cause_and_round_trips(tmp_path):
    data = load_survival_data(synthetic_incidents())
    model = ClearanceModel().fit(data.X, data.minutes, data.observed)

    acc = data.X[data.X["event_cause"] == "accident"].head(1)
    pot = data.X[data.X["event_cause"] == "pot_holes"].head(1)
    p_acc, p_pot = model.predict(acc).iloc[0], model.predict(pot).iloc[0]
    assert 20 < p_acc["median_min"] < 70
    assert p_pot["median_min"] > 1000
    assert p_acc["p90_min"] >= p_acc["median_min"]
    assert p_acc["p_cleared_1h"] > 0.5 > p_pot["p_cleared_1h"]

    path = tmp_path / "m.joblib"
    model.save(path)
    again = ClearanceModel.load(path).predict(acc).iloc[0]
    assert again["median_min"] == pytest.approx(p_acc["median_min"])


def test_model_ranks_better_than_chance():
    data = load_survival_data(synthetic_incidents(2000, seed=1))
    cut = 1500
    model = ClearanceModel().fit(data.X.iloc[:cut], data.minutes[:cut], data.observed[:cut])
    baseline = KaplanMeierByCause().fit(data.X.iloc[:cut], data.minutes[:cut], data.observed[:cut])
    test = slice(cut, None)
    c_model = concordance_index(data.minutes[test], data.observed[test], model.predict(data.X.iloc[test])["expected_min"])
    c_base = concordance_index(data.minutes[test], data.observed[test], baseline.predict(data.X.iloc[test]))
    assert c_model > 0.75 and c_base > 0.75


def test_auto_closed_rows_are_dropped():
    df = synthetic_incidents(200)
    auto = df.index[:30]
    df.loc[auto, "closed_datetime"] = None
    df.loc[auto, "status"] = "closed"              # closed by the system timeout, no close time
    data = load_survival_data(df)
    assert len(data.minutes) == 200 - 30
