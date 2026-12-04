"""Build the ground-outlet review list and group checks by walking zone."""

from collections import Counter


def plan(records, capacity: int) -> dict:
    rechecks = sorted(
        (row for row in records if row["review"]),
        key=lambda row: (row["recheck_reason"] != "outside-flow-profile",
                         -row["flow_shortfall_lpm"], row["walk_minutes"], row["id"]),
    )
    items = rechecks[:capacity]
    return {
        "capacity_unit": "ground_outlet_recheck_slots", "items": items,
        "checks_by_zone": dict(sorted(Counter(row["zone"] for row in items).items())),
        "pending_recheck_ids": [row["id"] for row in rechecks[capacity:]],
        "routine_clear_count": len(records) - len(rechecks),
    }
