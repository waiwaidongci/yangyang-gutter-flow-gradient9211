"""Persist the in-service model and the blind replacement comparisons."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from src.database import pool
from src.errors import Problem

SUMMARY = """id, dataset_id, incumbent_run_id, challenger_run_id, point_count, required_points,
revealed_count, state, blocked_reason, metrics, verdict, review_note, reviewer_id,
created_by, created_at, resolved_at, reviewed_at"""
FIELDS = SUMMARY.replace(",", " ").split()


def incumbent(conn):
    return conn.execute("SELECT run_id, updated_at FROM model_incumbent WHERE id=1").fetchone()


def set_incumbent(conn, run_id):
    conn.execute(
        """INSERT INTO model_incumbent(id, run_id, updated_at) VALUES (1, %s, now())
        ON CONFLICT(id) DO UPDATE SET run_id=EXCLUDED.run_id, updated_at=now()""",
        (run_id,),
    )


def insert(conn, *, dataset_id, incumbent_run_id, challenger_run_id, points, required_points,
           lock_sha256, incumbent_predictions, challenger_predictions, actor_id, key):
    created = conn.execute(
        f"""INSERT INTO model_comparisons(
            id, dataset_id, incumbent_run_id, challenger_run_id, points, point_count,
            required_points, lock_sha256, incumbent_predictions, challenger_predictions,
            created_by, request_key
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(created_by, request_key) DO NOTHING RETURNING {SUMMARY}""",
        (uuid4(), dataset_id, incumbent_run_id, challenger_run_id, Jsonb(points), len(points),
         required_points, lock_sha256, Jsonb(incumbent_predictions), Jsonb(challenger_predictions),
         actor_id, key),
    ).fetchone()
    if created:
        return created, True
    existing = conn.execute(
        f"SELECT {SUMMARY} FROM model_comparisons WHERE created_by=%s AND request_key=%s",
        (actor_id, key),
    ).fetchone()
    return existing, False


def require(conn, comparison_id, *, lock=False):
    statement = "SELECT * FROM model_comparisons WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    record = conn.execute(statement, (comparison_id,)).fetchone()
    if record is None:
        raise Problem(404, "comparison_missing", "Comparison was not found.")
    return record


def detail(conn, comparison_id):
    record = require(conn, comparison_id)
    return {
        **{field: record[field] for field in FIELDS},
        "lock_sha256": record["lock_sha256"],
        "points": record["points"],
        "revealed": record["revealed"],
    }


def visible(conn, comparison_id):
    """The locked list and both prediction sets, without any revealed flow."""
    record = require(conn, comparison_id)
    return {
        "comparison_id": record["id"],
        "dataset_id": record["dataset_id"],
        "incumbent_run_id": record["incumbent_run_id"],
        "challenger_run_id": record["challenger_run_id"],
        "lock_sha256": record["lock_sha256"],
        "required_points": record["required_points"],
        "point_count": record["point_count"],
        "state": record["state"],
        "points": record["points"],
        "incumbent_predictions": record["incumbent_predictions"],
        "challenger_predictions": record["challenger_predictions"],
        "revealed_count": record["revealed_count"],
    }


def update_reveal(conn, comparison_id, revealed, revealed_count, metrics, state):
    conn.execute(
        """UPDATE model_comparisons SET revealed=%s, revealed_count=%s, metrics=%s, state=%s,
        blocked_reason=NULL,
        resolved_at=CASE WHEN %s='ready' THEN COALESCE(resolved_at, now()) ELSE resolved_at END
        WHERE id=%s""",
        (Jsonb(revealed), revealed_count, Jsonb(metrics) if metrics is not None else None,
         state, state, comparison_id),
    )


def finalize(conn, comparison_id, verdict, reviewer_id, note):
    conn.execute(
        """UPDATE model_comparisons SET state=%s, verdict=%s, reviewer_id=%s, review_note=%s,
        reviewed_at=now() WHERE id=%s""",
        ("approved" if verdict == "approve" else "rejected", verdict, reviewer_id, note, comparison_id),
    )


def mark_stale_against(conn, incumbent_run_id, exclude_id):
    """Retire every pending comparison still comparing against the old incumbent."""
    return conn.execute(
        """UPDATE model_comparisons SET state='stale',
        blocked_reason='Incumbent replaced; re-arm against the in-service model.'
        WHERE state IN ('pending','ready') AND incumbent_run_id=%s AND id<>%s
        RETURNING id""",
        (incumbent_run_id, exclude_id),
    ).fetchall()


def list_comparisons(conn, state, limit, offset):
    condition = " WHERE state=%s" if state is not None else ""
    args = () if state is None else (state.value,)
    return conn.execute(
        f"SELECT {SUMMARY} FROM model_comparisons{condition} "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (*args, limit, offset),
    ).fetchall()


def dataset_rows(conn):
    """All ingested outlet rows, for the seen-outlet exclusion."""
    return [row["rows"] for row in conn.execute("SELECT rows FROM datasets")]


def revealed_fingerprints(conn):
    """Outlet profiles whose measurement was already revealed in any comparison."""
    profiles = set()
    for row in conn.execute("SELECT points, revealed FROM model_comparisons"):
        revealed = row["revealed"] or {}
        for point in row["points"]:
            if point["id"] in revealed:
                profiles.add(fingerprint_of_point(point))
    return profiles


def fingerprint_of_point(point):
    return tuple(round(float(point[field]), 6) for field in
                 ("basket_fill_pct", "canopy_cover_pct", "bend_count",
                  "slope_pct", "flush_rate_lpm"))


def run_dataset_id(conn, run_id):
    record = conn.execute("SELECT dataset_id FROM runs WHERE id=%s", (run_id,)).fetchone()
    return None if record is None else record["dataset_id"]


def run_rows(conn, run_id):
    dataset_id = run_dataset_id(conn, run_id)
    if dataset_id is None:
        return None
    record = conn.execute("SELECT rows FROM datasets WHERE id=%s", (dataset_id,)).fetchone()
    return None if record is None else record["rows"]
