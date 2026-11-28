"""Activity lifecycle event contracts (schema version 1).

Events are written to ``activity.outbox`` in the SAME transaction as the state change (ADR-006). The
relay that publishes them to EventBridge is a later phase; downstream consumers (Challenge,
Analytics) rely on these contracts. Payloads carry identifiers and state only: never JWTs, emails or
other personal data, and no habit names or descriptions.

Consumers apply occurrence events last-writer-wins by ``state_version`` (full state in every event).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HabitCreatedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID
    unit: str
    target_value: Decimal
    integration_metric: str | None
    status: Literal["ACTIVE"]


class HabitUpdatedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID
    changed_fields: list[Literal["name", "description", "unit"]]


class HabitArchivedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID
    removed_open_occurrences: int


class ScheduleVersionCreatedData(_Data):
    habit_id: uuid.UUID
    user_id: uuid.UUID | None = (
        None  # additive (Phase 3E): the owner, needed to attribute the version
    )
    schedule_version_id: uuid.UUID
    version_number: int
    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int]
    window_start: time
    window_end: time
    timezone: str
    effective_from: date
    effective_from_utc: datetime
    superseded_version_ids: list[uuid.UUID]


class OccurrenceStateData(_Data):
    occurrence_id: uuid.UUID
    habit_id: uuid.UUID
    user_id: uuid.UUID
    local_date: date
    status: Literal["DONE", "MISSED"]
    previous_status: Literal["OPEN", "MISSED"]
    progress_value: Decimal
    target_value: Decimal
    state_version: int
    completed_at: datetime | None
    closes_at: datetime
    late: bool
    cause: Literal["AUTO_CLOSED", "EXPLICIT", "MANUAL_LOG", "INTEGRATION_LOG"]
    # additive (Phase 3E): the immutable schedule version the occurrence belongs to and its IANA
    # zone
    schedule_version_id: uuid.UUID | None = None
    timezone: str | None = None


EVENT_TYPES: dict[str, type[_Data]] = {
    "activity.habit.created": HabitCreatedData,
    "activity.habit.updated": HabitUpdatedData,
    "activity.habit.archived": HabitArchivedData,
    "activity.schedule.version_created": ScheduleVersionCreatedData,
    "activity.occurrence.completed": OccurrenceStateData,  # DONE on time, from OPEN
    "activity.occurrence.missed": OccurrenceStateData,  # MISSED: auto-closed or explicit
    "activity.occurrence.corrected": OccurrenceStateData,  # MISSED -> DONE (late or early)
}
SCHEMA_VERSION = 1


class ActivityEvent(BaseModel):
    """Envelope a relay will publish: identical to the common event envelope fields."""

    model_config = ConfigDict(extra="forbid")
    event_id: uuid.UUID
    type: str
    version: int
    tenant_id: uuid.UUID
    correlation_id: str | None
    occurred_at: datetime
    data: dict[str, Any]


def validate_event(row: dict[str, Any]) -> ActivityEvent:
    """Build the envelope from an outbox row and validate ``data`` against the type's contract."""
    model = EVENT_TYPES[row["event_type"]]
    model.model_validate(row["payload"])
    return ActivityEvent(
        event_id=row["event_id"],
        type=row["event_type"],
        version=row["schema_version"],
        tenant_id=row["tenant_id"],
        correlation_id=row["correlation_id"],
        occurred_at=row["occurred_at"],
        data=row["payload"],
    )


def json_schemas() -> dict[str, dict[str, Any]]:
    """One JSON Schema per event type (published under contracts/events/)."""
    out: dict[str, dict[str, Any]] = {}
    for type_name, model in EVENT_TYPES.items():
        schema = model.model_json_schema()
        schema["title"] = type_name
        out[type_name] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"habitloop/events/{type_name}/v{SCHEMA_VERSION}",
            "type": "object",
            "title": type_name,
            "properties": {
                "event_id": {"type": "string", "format": "uuid"},
                "type": {"const": type_name},
                "version": {"const": SCHEMA_VERSION},
                "tenant_id": {"type": "string", "format": "uuid"},
                "correlation_id": {"type": ["string", "null"]},
                "occurred_at": {"type": "string", "format": "date-time"},
                "data": schema,
            },
            "required": ["event_id", "type", "version", "tenant_id", "occurred_at", "data"],
            "additionalProperties": False,
        }
    return out
