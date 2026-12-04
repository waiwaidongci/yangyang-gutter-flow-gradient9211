"""End-to-end tests for the blind replacement workflow.

The persistence layer is replaced with small in-memory fakes so the service
logic (locking, reveal, promotion and the exactly-one-winner rule) runs on
real domain code without a live PostgreSQL.
"""
import copy
import sys
import types
from types import SimpleNamespace

import pytest

if "psycopg.types.json" not in sys.modules:
    import psycopg
    pt = types.ModuleType("psycopg.types")
    pj = types.ModuleType("psycopg.types.json")
    pj.Jsonb = lambda value: value
    sys.modules["psycopg.types"] = pt
    sys.modules["psycopg.types.json"] = pj
    psycopg.types = pt

from src.domain import comparison, fixture
from src.domain.contract import RULE
from src.errors import Problem
from src.models import comparisons
from src.services import comparisons as service


class Conn:
    """Stands in for a pooled connection context; the fakes ignore transactions."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *_args):
        return self


class Fake:
    def __init__(self):
        self.store = {
            "incumbent": None,
            "comparisons": {},
            "datasets": {},
            "runs": {},
        }
        self.calls = []

    # -- comparison model surface ---------------------------------------
    def incumbent(self, _conn):
        return copy.deepcopy(self.store["incumbent"])

    def set_incumbent(self, _conn, run_id):
        self.store["incumbent"] = {"run_id": run_id, "updated_at": "t"}

    def insert(self, _conn, **fields):
        key = (fields["actor_id"], fields["key"])
        for record in self.store["comparisons"].values():
            if (record["created_by"], record["request_key"]) == key and fields["key"] is not None:
                return copy.deepcopy(record), False
        record = {
            "id": f"c{len(self.store['comparisons'])}",
            **{name: fields[name] for name in (
                "dataset_id", "incumbent_run_id", "challenger_run_id", "points",
                "required_points", "lock_sha256", "incumbent_predictions",
                "challenger_predictions")},
            "point_count": len(fields["points"]), "revealed": {}, "revealed_count": 0,
            "metrics": None, "state": "pending", "blocked_reason": None, "verdict": None,
            "review_note": None, "reviewer_id": None, "created_by": fields["actor_id"],
            "request_key": fields["key"],
        }
        self.store["comparisons"][record["id"]] = record
        return copy.deepcopy(record), True

    def require(self, _conn, comparison_id, *, lock=False):
        record = self.store["comparisons"].get(comparison_id)
        if record is None:
            raise Problem(404, "comparison_missing", "Comparison was not found.")
        return copy.deepcopy(record)

    def detail(self, conn, comparison_id):
        record = self.require(conn, comparison_id)
        return record

    def update_reveal(self, _conn, comparison_id, revealed, revealed_count, metrics, state):
        record = self.store["comparisons"][comparison_id]
        record.update(revealed=revealed, revealed_count=revealed_count, metrics=metrics,
                      state=state, blocked_reason=None)

    def finalize(self, _conn, comparison_id, verdict, reviewer_id, note):
        record = self.store["comparisons"][comparison_id]
        record.update(state="approved" if verdict == "approve" else "rejected",
                      verdict=verdict, reviewer_id=reviewer_id, review_note=note)

    def mark_stale_against(self, _conn, incumbent_run_id, exclude_id):
        retired = []
        for cid, record in self.store["comparisons"].items():
            if record["state"] in ("pending", "ready") \
                    and record["incumbent_run_id"] == incumbent_run_id and cid != exclude_id:
                record["state"] = "stale"
                retired.append({"id": cid})
        return retired

    def dataset_rows(self, _conn):
        return [d["rows"] for d in self.store["datasets"].values()]

    def revealed_fingerprints(self, _conn):
        profile = set()
        for record in self.store["comparisons"].values():
            for point in record["points"]:
                if point["id"] in record["revealed"]:
                    profile.add(comparisons.fingerprint_of_point(point))
        return profile

    def run_dataset_id(self, _conn, run_id):
        run = self.store["runs"].get(run_id)
        return None if run is None else run["dataset_id"]

    def run_rows(self, _conn, run_id):
        dataset_id = self.run_dataset_id(None, run_id)
        return None if dataset_id is None else self.store["datasets"][dataset_id]["rows"]


class FakeRuns:
    def __init__(self, fake):
        self.fake = fake

    def require_run(self, _conn, run_id):
        run = self.fake.store["runs"].get(run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        return copy.deepcopy(run)


class FakeAudit:
    def __init__(self):
        self.events = []

    def record(self, _conn, actor_id, action, resource, details):
        self.events.append((actor_id, action, str(resource), details))


@pytest.fixture()
def wired(monkeypatch):
    fake = Fake()
    audit = FakeAudit()
    fake_conn = Conn()

    class Pool:
        def connection(self):
            return fake_conn

    rows = fixture.sample_rows()
    # The challenger batch carries the blind outlets; the in-service model was
    # fit on a biased copy of the early history, so a clean challenger wins.
    corrupt = [{**row, "flow_lpm": round(row["flow_lpm"] + 8.0, 2) if row["observed"] else 0.0}
               for row in rows[:110]]
    fake.store["datasets"]["d1"] = {"id": "d1", "name": "G07", "rows": rows}
    fake.store["datasets"]["d_inc"] = {"id": "d_inc", "name": "INC", "rows": corrupt}
    fake.store["runs"]["inc"] = {
        "id": "inc", "dataset_id": "d_inc", "state": "succeeded",
        "report": {"metrics": {RULE["metric"]: 1.0}, "handoff": {"eligible": True}},
    }
    for run_id, quality in (("new", 1.0), ("dud", 4.2)):
        fake.store["runs"][run_id] = {
            "id": run_id, "dataset_id": "d1", "state": "succeeded",
            "report": {"metrics": {RULE["metric"]: quality}, "handoff": {"eligible": quality <= 3.1}},
        }
    fake.store["incumbent"] = {"run_id": "inc", "updated_at": "t"}

    methods = ["incumbent", "set_incumbent", "insert", "require", "detail", "update_reveal",
               "finalize", "mark_stale_against", "dataset_rows",
               "revealed_fingerprints", "run_dataset_id", "run_rows"]
    for name in methods:
        monkeypatch.setattr(service.comparisons, name, getattr(fake, name))
    monkeypatch.setattr(service, "runs", FakeRuns(fake))
    monkeypatch.setattr(service, "audit", audit)
    monkeypatch.setattr(service, "pool", Pool())
    # internal alias inside the service module
    monkeypatch.setitem(service.__dict__, "pool", Pool())
    return SimpleNamespace(fake=fake, audit=audit)


def point_entry(point, flow):
    return {**point, "observed": 1, "flow_lpm": flow}


def arm(wired, challenger="new", required=None):
    return service.arm("d1", challenger, required, "analyst", None)


WINNING_FLOW = 12.0


def reveal_points(wired, record, flows=None):
    pattern = [WINNING_FLOW] * record["point_count"] if flows is None else list(flows)
    for point, flow in zip(record["points"], pattern):
        service.reveal(record["id"], [point_entry(point, flow)], "analyst")


def test_blind_points_exclude_every_seen_outlet():
    rows = fixture.sample_rows()
    candidates = comparison.candidate_points(rows, comparison.seen_fingerprints([rows]))
    seen_ids = {row["id"] for row in rows if row["observed"]}
    assert candidates
    assert all(candidate["id"] not in seen_ids for candidate in candidates)


def test_renaming_a_seen_outlet_keeps_it_excluded():
    rows = fixture.sample_rows()
    history = next(row for row in rows if row["observed"])
    alias = {**history, "id": "alias-999", "observed": 0}
    assert comparison.candidate_points([alias], comparison.seen_fingerprints([rows])) == []


def test_arming_locks_points_and_retry_does_not_move_them(wired):
    first = arm(wired)
    again = arm(wired, required=first["required_points"])
    assert [p["id"] for p in again["points"]] == [p["id"] for p in first["points"]]
    assert again["lock_sha256"] == first["lock_sha256"]


def test_reveal_cannot_repeat_or_replay_the_list(wired):
    record = arm(wired)
    first, second = record["points"][0], record["points"][1]
    service.reveal(record["id"], [point_entry(first, 20.0)], "analyst")
    with pytest.raises(Problem) as repeat:
        service.reveal(record["id"], [point_entry(first, 20.0)], "analyst")
    assert repeat.value.code == "point_already_revealed"
    shifted = {**second, "basket_fill_pct": second["basket_fill_pct"] + 3,
               "observed": 1, "flow_lpm": 5.0}
    with pytest.raises(Problem) as mismatch:
        service.reveal(record["id"], [shifted], "analyst")
    assert mismatch.value.code == "point_profile_mismatch"
    with pytest.raises(Problem) as unmeasured:
        service.reveal(record["id"], [{**second, "observed": 0, "flow_lpm": 5.0}], "analyst")
    assert unmeasured.value.code == "measurement_not_observed"


def test_approval_waits_for_the_full_blind_set(wired):
    record = arm(wired)
    service.reveal(record["id"], [point_entry(record["points"][0], 20.0)], "analyst")
    with pytest.raises(Problem) as incomplete:
        service.decide(record["id"], "reviewer", "approve", "too early to sign")
    assert incomplete.value.code == "blind_points_incomplete"


def test_first_approved_comparison_takes_over(wired):
    a = arm(wired)
    b = arm(wired)
    reveal_points(wired, a)
    reveal_points(wired, b)
    approved = service.decide(a["id"], "reviewer", "approve", "first signer wins")
    assert approved["state"] == "approved"
    assert wired.fake.store["incumbent"]["run_id"] == "new"
    assert wired.fake.store["comparisons"][b["id"]]["state"] == "stale"
    with pytest.raises(Problem) as late:
        service.decide(b["id"], "reviewer", "approve", "late signer blocked")
    assert late.value.code == "comparison_stale"


def test_challenger_must_clear_the_original_gate(wired):
    record = arm(wired, challenger="dud")
    reveal_points(wired, record, [20.0] * record["point_count"])
    with pytest.raises(Problem) as gate:
        service.decide(record["id"], "reviewer", "approve", "quality gate fails")
    assert gate.value.code == "gate_not_met"


def test_challenger_must_have_lower_mae(wired):
    record = arm(wired, challenger="dud")
    # Force a tie by locking identical predictions on both sides is not
    # reachable through arming, so assert the direct rule instead: with the
    # same predictions the comparison reports no improvement.
    tied = comparison.score(record["points"], record["challenger_predictions"],
                            record["challenger_predictions"],
                            {p["id"]: WINNING_FLOW for p in record["points"]})
    assert tied["complete"] and not tied["challenger_better"]


def test_arming_fails_when_requested_points_are_missing(wired, monkeypatch):
    from src.errors import Problem
    with pytest.raises(Problem) as short:
        service.arm("d1", "new", 999, "analyst", None)
    assert short.value.code == "insufficient_blind_points"


def test_rearm_after_takeover_targets_the_new_incumbent(wired):
    a = arm(wired)
    reveal_points(wired, a)
    service.decide(a["id"], "reviewer", "approve", "a takes over")
    with pytest.raises(Problem) as same:
        service.arm("d1", "new", None, "analyst", None)
    assert same.value.code == "same_model"


def test_stale_comparison_still_reads_back(wired):
    a = arm(wired)
    b = arm(wired)
    reveal_points(wired, a)
    reveal_points(wired, b)
    service.decide(a["id"], "reviewer", "approve", "a wins the day")
    old = service.comparisons.require(None, a["id"])
    assert old["state"] == "approved" and old["lock_sha256"]
    stale = service.comparisons.require(None, b["id"])
    assert stale["state"] == "stale" and stale["lock_sha256"]
    assert stale["points"] == b["points"]
