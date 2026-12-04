from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.database import pool
from src.enums import ComparisonState, Role
from src.errors import Problem
from src.models import audit, comparisons, runs
from src.schemas.comparisons import (
    ComparisonDecision, ComparisonDetail, ComparisonInput, ComparisonItem,
    ComparisonWindow, IncumbentInput, IncumbentItem, RevealInput,
)
from src.security import current_user, require
from src.services import comparisons as service

router = APIRouter(prefix="/model-comparisons", tags=["Model replacement"])


@router.get("/incumbent", response_model=IncumbentItem)
def current_incumbent(_user=Depends(current_user)):
    with pool.connection() as conn:
        record = comparisons.incumbent(conn)
        if record is None:
            raise Problem(404, "incumbent_missing", "No in-service model has been set.")
        dataset_id = comparisons.run_dataset_id(conn, record["run_id"])
    if dataset_id is None:
        raise Problem(404, "incumbent_missing", "The in-service run has no observation batch.")
    return {**record, "dataset_id": dataset_id}


@router.put("/incumbent", response_model=IncumbentItem)
def bootstrap_incumbent(data: IncumbentInput, user=Depends(require(Role.REVIEWER))):
    """Set the first in-service model once; afterwards only approval may replace it."""
    with pool.connection() as conn:
        if comparisons.incumbent(conn) is not None:
            raise Problem(409, "incumbent_set",
                          "The in-service model can only change through an approved comparison.")
        if comparisons.run_dataset_id(conn, data.run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if runs.require_run(conn, data.run_id)["state"] != "succeeded":
            raise Problem(409, "run_not_complete", "The in-service model must be a successful run.")
        comparisons.set_incumbent(conn, data.run_id)
        audit.record(conn, user["id"], "comparison.incumbent_set", data.run_id, {})
        record = comparisons.incumbent(conn)
        dataset_id = comparisons.run_dataset_id(conn, data.run_id)
    return {**record, "dataset_id": dataset_id}


@router.get("", response_model=list[ComparisonItem])
def list_comparisons(
    state: ComparisonState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    with pool.connection() as conn:
        return comparisons.list_comparisons(conn, state, limit, offset)


@router.post("", response_model=ComparisonDetail, status_code=201)
def arm(
    data: ComparisonInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"compare-arm:{user['id']}", 20):
        raise Problem(429, "compare_limited", "Comparison quota reached.")
    return service.arm(data.dataset_id, data.challenger_run_id, data.required_points, user["id"], key)


@router.get("/{comparison_id}", response_model=ComparisonDetail)
def comparison(comparison_id: UUID, _user=Depends(current_user)):
    with pool.connection() as conn:
        return comparisons.detail(conn, comparison_id)


@router.get("/{comparison_id}/window", response_model=ComparisonWindow)
def window(comparison_id: UUID, _user=Depends(current_user)):
    """Locked blind points and both prediction sets; intentionally no measurements."""
    with pool.connection() as conn:
        return comparisons.visible(conn, comparison_id)


@router.post("/{comparison_id}/reveal", response_model=ComparisonDetail)
def reveal(comparison_id: UUID, data: RevealInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"compare-reveal:{user['id']}", 20):
        raise Problem(429, "compare_limited", "Reveal quota reached.")
    return service.reveal(comparison_id, [row.model_dump() for row in data.observations], user["id"])


@router.put("/{comparison_id}/review", response_model=ComparisonDetail)
def review(comparison_id: UUID, data: ComparisonDecision, user=Depends(require(Role.REVIEWER))):
    return service.decide(comparison_id, user["id"], data.verdict, data.note)
