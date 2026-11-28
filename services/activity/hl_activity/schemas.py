"""Request/response models for the Activity Service.

Requests forbid unknown fields, so a client-supplied ``tenant_id`` / ``user_id`` is rejected
with 422 rather than ignored: identity comes only from the verified token.
"""

from __future__ import annotations

import re
import uuid
import zoneinfo
from datetime import date, datetime, time
from decimal import Decimal
from functools import cache
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .schedule import Schedule

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
ALL_WEEKDAYS = [1, 2, 3, 4, 5, 6, 7]
Metric = Literal["steps", "workout_minutes", "sleep_hours", "mindful_minutes"]
Quantity = Annotated[Decimal, Field(gt=0, le=1_000_000, max_digits=12, decimal_places=3)]


@cache
def _timezones() -> frozenset[str]:
    return frozenset(zoneinfo.available_timezones())


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _clean_text(value: str, minimum: int, maximum: int, label: str) -> str:
    value = value.strip()
    if not minimum <= len(value) <= maximum or _CONTROL.search(value):
        raise ValueError(
            f"{label} must be {minimum}-{maximum} characters without control characters"
        )
    return value


class ScheduleIn(StrictModel):
    """DAILY (all seven weekdays) or WEEKLY_DAYS (one to six distinct ISO weekdays, 1 = Monday)."""

    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int] | None = Field(
        default=None, description="ISO weekdays 1-7; required for WEEKLY_DAYS; omit for DAILY"
    )
    window_start: time = Field(default=time(0, 0), description="Local time, e.g. 07:00")
    window_end: time = Field(default=time(23, 59), description="Local time on the SAME day")
    timezone: str = Field(description="IANA time zone, e.g. Europe/Berlin")

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, v: str) -> str:
        if v not in _timezones():
            raise ValueError("must be a valid IANA time zone")
        return v

    @field_validator("window_start", "window_end")
    @classmethod
    def _whole_seconds(cls, v: time) -> time:
        if v.microsecond or v.tzinfo is not None:
            raise ValueError("must be a local time with at most second precision")
        return v

    @model_validator(mode="after")
    def _normalise(self) -> ScheduleIn:
        if self.window_start >= self.window_end:
            raise ValueError("window_end must be later than window_start on the same local day")
        days = self.weekdays
        if days is not None:
            if any(d < 1 or d > 7 for d in days):
                raise ValueError("weekdays must be ISO weekdays between 1 and 7")
            if len(set(days)) != len(days):
                raise ValueError("weekdays must not contain duplicates")
        if self.frequency == "DAILY":
            if days is not None and sorted(days) != ALL_WEEKDAYS:
                raise ValueError("a DAILY schedule covers all seven weekdays; use WEEKLY_DAYS")
            self.weekdays = list(ALL_WEEKDAYS)
        else:
            if not days:
                raise ValueError("WEEKLY_DAYS requires at least one weekday")
            self.weekdays = sorted(days)
            if self.weekdays == ALL_WEEKDAYS:  # seven distinct days normalise to DAILY
                self.frequency = "DAILY"
        return self

    def to_schedule(self) -> Schedule:
        return Schedule(
            self.frequency,
            tuple(self.weekdays or ALL_WEEKDAYS),
            self.window_start,
            self.window_end,
            self.timezone,
        )


class HabitCreate(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    unit: str = Field(default="times", min_length=1, max_length=20)
    target_value: Quantity = Decimal(1)
    integration_metric: Metric | None = Field(
        default=None, description="Reserved for normalised wearable events (not used yet)"
    )
    schedule: ScheduleIn

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "Morning run",
                    "description": "Easy 5 km",
                    "unit": "km",
                    "target_value": "5",
                    "schedule": {
                        "frequency": "WEEKLY_DAYS",
                        "weekdays": [1, 3, 5],
                        "window_start": "06:00",
                        "window_end": "09:00",
                        "timezone": "Europe/Berlin",
                    },
                }
            ]
        },
    )

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return _clean_text(v, 1, 80, "name")

    @field_validator("unit")
    @classmethod
    def _unit(cls, v: str) -> str:
        return _clean_text(v, 1, 20, "unit")

    @field_validator("description")
    @classmethod
    def _description(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if _CONTROL.search(v.replace("\n", " ")):
            raise ValueError("description must not contain control characters")
        return v or None


class HabitPatch(StrictModel):
    """Permitted updates. The target is fixed at creation so earned credit never changes."""

    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    unit: str | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def _something(self) -> HabitPatch:
        if not self.model_fields_set:
            raise ValueError("provide at least one of name, description, unit")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        if "unit" in self.model_fields_set and self.unit is None:
            raise ValueError("unit cannot be null")
        return self

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        return None if v is None else _clean_text(v, 1, 80, "name")

    @field_validator("unit")
    @classmethod
    def _unit(cls, v: str | None) -> str | None:
        return None if v is None else _clean_text(v, 1, 20, "unit")

    @field_validator("description")
    @classmethod
    def _description(cls, v: str | None) -> str | None:
        return None if v is None else (v.strip() or None)


class LogCreate(StrictModel):
    value: Quantity | None = Field(
        default=None, description="Quantity recorded; may be omitted only when the target is 1"
    )
    logged_at: AwareDatetime | None = Field(
        default=None, description="When it happened (timezone required); defaults to now"
    )
    note: str | None = Field(default=None, max_length=500)

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"value": "5", "logged_at": "2026-12-05T06:42:00+01:00"}]},
    )


class ScheduleVersionOut(BaseModel):
    id: uuid.UUID
    version_number: int
    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int]
    window_start: time
    window_end: time
    timezone: str
    effective_from: date
    effective_from_utc: datetime
    created_at: datetime
    created_by_source: Literal["USER", "RECOMMENDATION"] = "USER"
    superseded: bool


class HabitOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    unit: str
    target_value: Decimal
    integration_metric: str | None
    status: Literal["ACTIVE", "ARCHIVED"]
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None
    schedule: ScheduleVersionOut | None = Field(description="The version in force now")
    pending_schedule: ScheduleVersionOut | None = Field(
        description="A scheduled change that takes effect at the next local midnight"
    )


class OccurrenceOut(BaseModel):
    id: uuid.UUID
    habit_id: uuid.UUID
    schedule_version_id: uuid.UUID
    local_date: date
    window_start_utc: datetime
    window_end_utc: datetime
    closes_at: datetime
    late_deadline: datetime
    target_value: Decimal
    progress_value: Decimal
    status: Literal["OPEN", "DONE", "MISSED"]
    missed_reason: Literal["AUTO_CLOSED", "EXPLICIT"] | None
    late: bool
    completed_at: datetime | None
    state_version: int


class LogOut(BaseModel):
    id: uuid.UUID
    habit_id: uuid.UUID
    occurrence_id: uuid.UUID
    source: Literal["MANUAL", "INTEGRATION"]
    value: Decimal
    event_time: datetime
    ingested_at: datetime
    note: str | None


class LogResult(BaseModel):
    log: LogOut
    occurrence: OccurrenceOut
    duplicate: bool = Field(description="True when this Idempotency-Key was already processed")
    transition: Literal["NONE", "COMPLETED", "CORRECTED"]


class MissedResult(BaseModel):
    occurrence: OccurrenceOut
    changed: bool
