"""Predict post-cleaning outlet flow with a stage-wise robust tree ensemble."""

import numpy as np
from sklearn.ensemble import GradientBoostingRegressor
from sklearn.model_selection import train_test_split

from src.domain.numeric import matrix, number


INPUTS = ("basket_fill_pct", "canopy_cover_pct", "bend_count", "slope_pct", "flush_rate_lpm")
SEED = 5111


def fit(learn):
    """Fit the shared predictor so comparisons replay the exact same model."""
    model = GradientBoostingRegressor(
        loss="huber", n_estimators=145, max_depth=2, min_samples_leaf=5, learning_rate=.055,
        random_state=SEED,
    )
    model.fit(matrix(learn, INPUTS), [row["flow_lpm"] for row in learn])
    return model


def estimate(model, target):
    return np.maximum(0, model.predict(matrix(target, INPUTS)))


def predict(learn, target):
    return estimate(fit(learn), target)


def evaluate(rows, params):
    ordered = sorted(rows, key=lambda row: row["id"])
    history = [row for row in ordered if row["observed"]]
    queued = [row for row in ordered if not row["observed"]]
    if len(history) < 30 or np.ptp([row["flow_lpm"] for row in history]) < 0.1:
        raise ValueError("Provide at least 30 measured outlets with varying water flow.")
    if any(row["flow_lpm"] for row in queued):
        raise ValueError("Unmeasured outlets must use zero for flow_lpm.")
    train, holdout = train_test_split(history, test_size=.25, random_state=SEED)
    scored = predict(train, holdout)
    actual = np.asarray([row["flow_lpm"] for row in holdout])
    margin = max(0, float(np.quantile(scored - actual, .85)))
    fit_rows = history if queued else train
    selected = queued or holdout
    estimates = predict(fit_rows, selected) if queued else scored
    support = matrix(fit_rows, INPUTS)
    low, high = support.min(axis=0), support.max(axis=0)
    records = []
    for row, prediction, features in zip(selected, estimates, matrix(selected, INPUTS)):
        lower = max(0, prediction - margin)
        extrapolated = bool(np.any((features < low) | (features > high)))
        reason = "outside-flow-profile" if extrapolated else (
            "under-minimum" if lower < params.minimum_flow_lpm else "routine-clear"
        )
        records.append({
            "id": row["id"], "zone": row["zone"], "walk_minutes": row["walk_minutes"],
            "expected_flow_lpm": number(prediction), "conservative_flow_lpm": number(lower),
            "flow_shortfall_lpm": number(max(0, params.minimum_flow_lpm - lower)),
            "recheck_reason": reason, "review": reason != "routine-clear",
        })
    return {
        "metrics": {"holdout_gutter_mae_lpm": number(np.mean(np.abs(actual - scored))),
                    "holdout_train_median_mae_lpm": number(np.mean(np.abs(
                        actual - np.median([row["flow_lpm"] for row in train])
                    )))},
        "diagnostics": {"holdout_outlets": len(holdout), "minimum_flow_lpm": params.minimum_flow_lpm,
                        "holdout_overprediction_margin_lpm": number(margin),
                        "release_source": "queued" if queued else "held-out-replay"},
        "records": records,
    }
