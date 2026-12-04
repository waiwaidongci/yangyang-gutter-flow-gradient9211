"""Arm blind comparisons, reveal measurements, and promote the first approved model."""

from src.database import pool
from src.domain import comparison, contract
from src.domain.contract import RULE
from src.errors import Problem
from src.models import audit, comparisons, runs

APPROVAL_LOCK = 71929


def _succeeded(conn, run_id):
    run = runs.require_run(conn, run_id)
    if run["state"] != "succeeded":
        raise Problem(409, "run_not_complete", "Comparison needs successful runs on both sides.")
    return run


def arm(dataset_id, challenger_run_id, required_points, actor_id, key):
    with pool.connection() as conn:
        in_service = comparisons.incumbent(conn)
        if in_service is None:
            raise Problem(409, "incumbent_unset", "Set the in-service model before arming a comparison.")
        incumbent_run_id = in_service["run_id"]
        if str(challenger_run_id) == str(incumbent_run_id):
            raise Problem(409, "same_model", "A challenger must differ from the in-service model.")
        challenger = _succeeded(conn, challenger_run_id)
        if challenger["dataset_id"] != dataset_id:
            raise Problem(409, "dataset_mismatch", "The challenger run used a different observation batch.")
        incumbent_rows = comparisons.run_rows(conn, incumbent_run_id)
        challenger_rows = comparisons.run_rows(conn, challenger_run_id)
        if incumbent_rows is None or challenger_rows is None:
            raise Problem(409, "run_not_complete", "Both runs need a readable observation batch.")
        seen = comparison.seen_fingerprints(
            comparisons.dataset_rows(conn), comparisons.revealed_fingerprints(conn))
        candidates = comparison.candidate_points(challenger_rows, seen)
        limit = comparison.DEFAULT_POINTS if required_points is None else required_points
        if limit > len(candidates):
            # "凑不齐原定点数就等": never shrink the requested set, wait for new points.
            raise Problem(409, "insufficient_blind_points",
                          f"Only {len(candidates)} blind points are available; wait for more.")
        points = comparison.sample_points(candidates, limit)
        required = len(points)
        incumbent_history = [row for row in incumbent_rows if row["observed"]]
        challenger_history = [row for row in challenger_rows if row["observed"]]
        if not incumbent_history or not challenger_history:
            raise Problem(409, "unfitted_model",
                          "Both the in-service and challenger batches need measured outlets.")
        incumbent_predictions = comparison.predict_all(incumbent_history, points)
        challenger_predictions = comparison.predict_all(challenger_history, points)
        lock = comparison.lock_digest(points, incumbent_predictions, challenger_predictions)
        record, created = comparisons.insert(
            conn, dataset_id=dataset_id, incumbent_run_id=incumbent_run_id,
            challenger_run_id=challenger_run_id, points=points, required_points=required,
            lock_sha256=lock, incumbent_predictions=incumbent_predictions,
            challenger_predictions=challenger_predictions, actor_id=actor_id, key=key,
        )
        if created:
            audit.record(conn, actor_id, "comparison.armed", record["id"], {
                "points": len(points), "locked_sha256": lock,
            })
        elif record["state"] == "stale" or record["incumbent_run_id"] != incumbent_run_id:
            raise Problem(409, "request_key_stale",
                          "That idempotency key belongs to an outdated comparison; use a new key.")
        return comparisons.detail(conn, record["id"])


def reveal(comparison_id, entries, actor_id):
    with pool.connection() as conn:
        record = comparisons.require(conn, comparison_id, lock=True)
        if record["state"] == "stale":
            raise Problem(409, "comparison_stale", "Re-arm this comparison against the in-service model.")
        if record["state"] not in ("pending", "ready"):
            raise Problem(409, "comparison_final", "This comparison is already decided.")
        merged = {**record["revealed"], **comparison.parse_reveal(
            record["points"], record["revealed"] or {}, entries)}
        metrics = comparison.score(
            record["points"], record["incumbent_predictions"],
            record["challenger_predictions"], merged,
        )
        state = "ready" if metrics and metrics["complete"] else "pending"
        comparisons.update_reveal(conn, comparison_id, merged, len(merged), metrics, state)
        audit.record(conn, actor_id, "comparison.revealed", comparison_id, {
            "points": len(merged), "state": state,
        })
        return comparisons.detail(conn, comparison_id)


def decide(comparison_id, actor_id, verdict, note):
    with pool.connection() as conn:
        # Acquire the promotion lock before the row lock.  Two reviewers
        # approving different comparisons then serialize here; taking the row
        # lock first would let each hold its own row while waiting on the
        # other's, a deadlock.
        if verdict == "approve":
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (APPROVAL_LOCK,))
        record = comparisons.require(conn, comparison_id, lock=True)
        if record["state"] in ("approved", "rejected"):
            if record["verdict"] == verdict and record["review_note"] == note:
                return comparisons.detail(conn, comparison_id)
            raise Problem(409, "comparison_final", "This comparison already has a final decision.")
        if record["state"] == "stale":
            raise Problem(409, "comparison_stale", "Re-arm this comparison before signing it.")
        if verdict == "approve":
            metrics = record["metrics"]
            if not metrics or not metrics["complete"]:
                raise Problem(409, "blind_points_incomplete",
                              "Reveal every required blind point before approving.")
            in_service = comparisons.incumbent(conn)
            if in_service is None or in_service["run_id"] != record["incumbent_run_id"]:
                raise Problem(409, "incumbent_changed",
                              "The incumbent changed since arming; re-arm before approval.")
            challenger = runs.require_run(conn, record["challenger_run_id"])
            if challenger["report"]["metrics"][RULE["metric"]] > RULE["threshold"]:
                raise Problem(409, "gate_not_met", "The challenger did not meet the original quality gate.")
            if not metrics["challenger_better"]:
                raise Problem(409, "challenger_not_better",
                              "The challenger MAE is not lower than the incumbent.")
            comparisons.finalize(conn, comparison_id, verdict, actor_id, note)
            comparisons.set_incumbent(conn, record["challenger_run_id"])
            retired = comparisons.mark_stale_against(conn, record["incumbent_run_id"], comparison_id)
            audit.record(conn, actor_id, "comparison.approved", comparison_id, {
                "challenger_run_id": str(record["challenger_run_id"]),
                "incumbent_run_id": str(record["incumbent_run_id"]),
                "superseded": [str(row["id"]) for row in retired],
            })
        else:
            comparisons.finalize(conn, comparison_id, verdict, actor_id, note)
            audit.record(conn, actor_id, "comparison.rejected", comparison_id, {})
        return comparisons.detail(conn, comparison_id)


def publication(conn, comparison_id):
    record = comparisons.require(conn, comparison_id)
    if record["state"] != "approved":
        raise Problem(409, "comparison_not_approved", "Only an approved takeover can be published.")
    return {
        "comparison_id": record["id"],
        "resource": contract.RESOURCE,
        "dataset_id": record["dataset_id"],
        "incumbent_run_id": record["incumbent_run_id"],
        "challenger_run_id": record["challenger_run_id"],
        "lock_sha256": record["lock_sha256"],
        "required_points": record["required_points"],
        "revealed": record["revealed"],
        "metrics": record["metrics"],
        "review": {"reviewer_id": record["reviewer_id"], "note": record["review_note"],
                   "reviewed_at": record["reviewed_at"]},
    }
