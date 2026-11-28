"""The Analytics consumer's view of the Activity and Challenge event contracts (schema version 1).

Only the fields the projection needs are modelled; unknown (additive) fields are ignored so
producers can extend a v1 payload without breaking this consumer. Tests compare these models with
the committed JSON Schemas in ``contracts/events``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ACTIVITY_TYPES = {
    "activity.habit.created",
    "activity.habit.archived",
    "activity.schedule.version_created",
    "activity.occurrence.completed",
    "activity.occurrence.missed",
    "activity.occurrence.corrected",
}
IGNORED_TYPES = {"activity.habit.updated"}  # names/descriptions only: nothing analytical
CHALLENGE_TYPES = {
    "challenge.challenge.created",
    "challenge.challenge.cancelled",
    "challenge.participation.joined",
    "challenge.participation.left",
    "challenge.participation.progressed",
    "challenge.participation.completed",
    "challenge.participation.finalised",
}
PARTICIPATION_TYPES = {t for t in CHALLENGE_TYPES if t.startswith("challenge.participation.")}
SUPPORTED = ACTIVITY_TYPES | CHALLENGE_TYPES


class _Data(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Envelope(BaseModel):
    model_config = ConfigDict(extra="ignore")
    event_id: uuid.UUID
    type: str
    version: Literal[1]
    tenant_id: uuid.UUID
    correlation_id: str | None = None
    occurred_at: datetime
    data: dict[str, Any]


class OccurrenceData(_Data):
    occurrence_id: uuid.UUID
    habit_id: uuid.UUID
    user_id: uuid.UUID
    local_date: date
    status: Literal["DONE", "MISSED"]
    state_version: int = Field(ge=1)
    completed_at: datetime | None
    late: bool
    schedule_version_id: uuid.UUID | None = None
    timezone: str | None = None


class HabitCreatedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID
    unit: str
    target_value: float


class HabitArchivedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID


class ScheduleVersionData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID | None = None  # absent in events written before Phase 3E
    schedule_version_id: uuid.UUID
    version_number: int = Field(ge=1)
    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int]
    window_start: time
    window_end: time
    timezone: str
    effective_from: date
    effective_from_utc: datetime
    superseded_version_ids: list[uuid.UUID] = []


class ChallengeData(_Data):
    challenge_id: uuid.UUID
    owner_tenant_id: uuid.UUID
    entity_version: int = Field(ge=1)


class ChallengeCreatedData(ChallengeData):
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_value: int
    starts_on: date
    ends_on: date


class ChallengeCancelledData(ChallengeData):
    cancelled_at: datetime


class ParticipationData(ChallengeData):
    participation_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    habit_id: uuid.UUID
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_value: int
    status: Literal["ACTIVE", "COMPLETED", "LEFT"]
    progress: int = Field(ge=0)
    finalized_at: datetime | None
    reconciled: bool


MODELS: dict[str, type[_Data]] = {
    "activity.habit.created": HabitCreatedData,
    "activity.habit.archived": HabitArchivedData,
    "activity.schedule.version_created": ScheduleVersionData,
    "activity.occurrence.completed": OccurrenceData,
    "activity.occurrence.missed": OccurrenceData,
    "activity.occurrence.corrected": OccurrenceData,
    "challenge.challenge.created": ChallengeCreatedData,
    "challenge.challenge.cancelled": ChallengeCancelledData,
    **dict.fromkeys(PARTICIPATION_TYPES, ParticipationData),
}
