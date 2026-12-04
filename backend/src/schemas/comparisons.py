from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Observation
from src.enums import ComparisonState, Verdict


class IncumbentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID


class IncumbentItem(BaseModel):
    run_id: UUID
    dataset_id: UUID
    updated_at: datetime


class ComparisonInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    challenger_run_id: UUID
    required_points: int | None = Field(None, ge=1, le=200)


class RevealInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    observations: list[Observation] = Field(min_length=1, max_length=20)


class ComparisonDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Verdict
    note: str = Field(min_length=8, max_length=600)


class ComparisonItem(BaseModel):
    id: UUID
    dataset_id: UUID
    incumbent_run_id: UUID
    challenger_run_id: UUID
    point_count: int
    required_points: int
    revealed_count: int
    state: ComparisonState
    blocked_reason: str | None
    metrics: dict[str, Any] | None
    verdict: Verdict | None
    review_note: str | None
    reviewer_id: UUID | None
    created_by: UUID
    created_at: datetime
    resolved_at: datetime | None
    reviewed_at: datetime | None


class ComparisonDetail(ComparisonItem):
    lock_sha256: str
    points: list[dict[str, Any]]
    revealed: dict[str, float]


class ComparisonWindow(BaseModel):
    """The locked blind list and predictions, before any measurement is revealed."""

    comparison_id: UUID
    dataset_id: UUID
    incumbent_run_id: UUID
    challenger_run_id: UUID
    lock_sha256: str
    required_points: int
    point_count: int
    state: ComparisonState
    points: list[dict[str, Any]]
    incumbent_predictions: dict[str, float]
    challenger_predictions: dict[str, float]
    revealed_count: int
