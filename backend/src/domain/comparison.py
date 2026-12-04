"""Blind-point replacement test between two flow models.

A comparison locks the blind outlet point list and both models' predictions
before any measured flow is revealed.  Outlets that any model has seen
(observed rows in any ingested batch) are excluded from the point list;
outlet identity is compared by feature fingerprint, so renaming an outlet
does not re-qualify it.  Reveals are append-only, so retries can never
swap the locked points.  The first comparison approved against the
in-service model takes over; every other pending comparison based on the
previous incumbent becomes stale and must be re-armed against the new
incumbent before it can be signed again.
"""

import hashlib
import json

import numpy as np

from src.domain import algorithm
from src.domain.numeric import number
from src.errors import Problem

POINT_FIELDS = algorithm.INPUTS
MAX_REVEAL_BATCH = 20
DEFAULT_POINTS = 10


def fingerprint(row):
    """Identity of a physical outlet: its measured input profile.

    Comparing profiles rather than ids means renaming an outlet in a later
    batch cannot smuggle a point that a model already trained on.
    """
    return tuple(round(float(row[field]), 6) for field in POINT_FIELDS)


def seen_fingerprints(dataset_rows_list, revealed_fingerprints=()):
    """Every observed outlet profile in any batch plus every revealed blind point.

    Congesting both sources means a point a model trained on -- even one
    re-listed under a new id -- and a point whose measurement was already
    revealed can never return to a fresh blind list.
    """
    seen = set(revealed_fingerprints)
    for rows in dataset_rows_list:
        for row in rows:
            if row["observed"]:
                seen.add(fingerprint(row))
    return seen


def candidate_points(challenger_rows, seen):
    """Unmeasured challenger outlets that no model has ever seen."""
    points = []
    for row in sorted(challenger_rows, key=lambda item: str(item["id"])):
        if row["observed"] or fingerprint(row) in seen:
            continue
        points.append({
            "id": row["id"], "zone": row["zone"], "walk_minutes": row["walk_minutes"],
            **{field: row[field] for field in POINT_FIELDS},
        })
    return points


def sample_points(points, limit):
    """Deterministic spread over the candidate list, never reshuffled on retry."""
    if len(points) <= limit:
        return points
    step = len(points) / limit
    return [points[int(index * step)] for index in range(limit)]


def lock_digest(points, incumbent_predictions, challenger_predictions):
    payload = json.dumps(
        {"points": points, "incumbent": incumbent_predictions, "challenger": challenger_predictions},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def predict_all(training_rows, target_rows):
    model = algorithm.fit(training_rows)
    return {row["id"]: number(algorithm.estimate(model, [row])[0]) for row in target_rows}


def score(points, incumbent_predictions, challenger_predictions, revealed):
    """Deterministic comparison metrics over the locked points, or None.

    The comparison is only complete once every locked point has its measurement
    revealed -- "凑不齐原定点数就等": a partial subset cannot be promoted.
    """
    ordered = [point for point in points if point["id"] in revealed]
    if not ordered:
        return None
    incumbent_errors, challenger_errors, per_point = [], [], []
    for point in ordered:
        actual = float(revealed[point["id"]])
        incumbent_prediction = incumbent_predictions[point["id"]]
        challenger_prediction = challenger_predictions[point["id"]]
        incumbent_error = abs(incumbent_prediction - actual)
        challenger_error = abs(challenger_prediction - actual)
        incumbent_errors.append(incumbent_error)
        challenger_errors.append(challenger_error)
        per_point.append({
            "id": point["id"], "flow_lpm": number(actual),
            "incumbent_prediction_lpm": incumbent_prediction,
            "challenger_prediction_lpm": challenger_prediction,
            "incumbent_error_lpm": number(incumbent_error),
            "challenger_error_lpm": number(challenger_error),
        })
    incumbent_mae = float(np.mean(incumbent_errors))
    challenger_mae = float(np.mean(challenger_errors))
    complete = len(ordered) >= len(points)
    return {
        "point_count": len(ordered), "required_points": len(points),
        "complete": complete,
        "incumbent_mae_lpm": number(incumbent_mae),
        "challenger_mae_lpm": number(challenger_mae),
        "challenger_better": complete and challenger_mae < incumbent_mae,
        "points": per_point,
    }


def parse_reveal(points, revealed, entries):
    """Validate appended measurements and return {id: flow} for this batch.

    A measurement must name a locked blind point, match that point's locked
    input profile, and be marked observed.  Re-revealing a point, even in a
    retried request, is refused so the locked list never shifts.
    """
    locked = {point["id"]: point for point in points}
    batch = {}
    for entry in entries:
        identifier = entry["id"]
        if identifier not in locked:
            raise Problem(422, "point_not_locked", f"Point {identifier} is not in the locked blind list.")
        if identifier in revealed or identifier in batch:
            raise Problem(409, "point_already_revealed", f"Point {identifier} already has a revealed measurement.")
        if int(entry["observed"]) != 1:
            raise Problem(422, "measurement_not_observed", f"Point {identifier} must carry an observed measurement.")
        if fingerprint(entry) != fingerprint(locked[identifier]):
            raise Problem(422, "point_profile_mismatch",
                          f"Point {identifier} does not match the locked input profile.")
        batch[identifier] = float(entry["flow_lpm"])
    if not batch:
        raise Problem(422, "empty_reveal", "Provide at least one measured point.")
    if len(batch) > MAX_REVEAL_BATCH:
        raise Problem(422, "reveal_batch_too_large", f"Reveal at most {MAX_REVEAL_BATCH} points per request.")
    return batch
