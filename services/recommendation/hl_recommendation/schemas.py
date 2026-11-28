"""Request/response models for the Recommendation Service (requests forbid unknown fields)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["ACTIVE", "ACCEPTING", "ACCEPTED", "DISMISSED", "STALE", "EXPIRED"]
RecType = Literal["TIMING_SHIFT", "FREQUENCY_REDUCTION", "FREQUENCY_INCREASE"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerateRequest(StrictModel):
    habit_id: uuid.UUID


class DismissRequest(StrictModel):
    reason: str | None = Field(default=None, max_length=200)


class ScheduleSnapshot(BaseModel):
    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int]
    window_start: str
    window_end: str
    timezone: str


class ObservationWindow(BaseModel):
    from_date: date
    to_date: date
    as_of_date: date


class AnalyticsBasis(BaseModel):
    summary_revision: int | None = None
    dashboard_version: int | None = None
    summary_updated_at: datetime | None = None


class RecommendationOut(BaseModel):
    id: uuid.UUID
    habit_id: uuid.UUID
    status: Status
    rule: Literal["R1", "R2", "R3"]
    type: RecType
    algorithm_version: str
    explanation: str
    confidence: float = Field(
        description="Ranking score used to pick one proposal per habit: "
        "min(1, closed/28) x (margin_pp/100 + 0.5). "
        "It can exceed 1 and is NOT a probability; do not show it as a percentage"
    )
    evidence: dict[str, Any] = Field(
        description="Observed counts and percentages behind the proposal"
    )
    original_schedule: ScheduleSnapshot
    proposed_schedule: ScheduleSnapshot
    source_schedule_version: int = Field(
        description="The schedule version the proposal was computed on"
    )
    observation_window: ObservationWindow
    analytics_basis: AnalyticsBasis
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    stale_reason: str | None = None
    dismiss_reason: str | None = None
    accepted_schedule_version: int | None = None
    effective_from: date | None = Field(
        default=None, description="Local date the accepted schedule starts (next local midnight)"
    )


class HistoryEntry(BaseModel):
    from_status: Status | None
    to_status: Status
    reason: str | None
    at: datetime


class RecommendationDetail(RecommendationOut):
    history: list[HistoryEntry]


Outcome = Literal[
    "RECOMMENDED",
    "EXISTING",
    "INSUFFICIENT_HISTORY",
    "NO_QUALIFYING_RECOMMENDATION",
    "BLOCKED",
]


class Needs(BaseModel):
    closed_required: int
    closed_observed: int
    done_required: int
    done_observed: int


class GenerateResult(BaseModel):
    outcome: Outcome
    reason: str | None = Field(
        default=None,
        description="BLOCKED: PENDING_SCHEDULE_CHANGE | HABIT_ARCHIVED | ANALYTICS_BEHIND | "
        "DATA_INCOMPLETE | DISMISSED_COOLDOWN",
    )
    message: str
    recommendation: RecommendationOut | None = None
    needs: Needs | None = None
    observation_window: ObservationWindow | None = None
    superseded_recommendation_id: uuid.UUID | None = None


class AcceptResult(BaseModel):
    recommendation: RecommendationOut
    schedule_version_id: uuid.UUID
    schedule_version: int
    effective_from: date
    replayed: bool = Field(description="True when Activity had already applied this acceptance")
