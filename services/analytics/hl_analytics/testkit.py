"""Test support: builders for Activity and Challenge event envelopes as the producers emit them (contract v1).

Shipped inside the package only because pytest's importlib mode cannot share helpers between test
modules; it contains no logic used at runtime.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)  # Wednesday of ISO week 2026-W50
TZ = "Europe/Berlin"


class Ids:
    """Stable identifiers for one test's actors."""

    def __init__(self) -> None:
        self.tenant = str(uuid.uuid4())
        self.user = str(uuid.uuid4())
        self.habit = str(uuid.uuid4())
        self.version = str(uuid.uuid4())


def envelope(tenant: str, type_: str, data: dict[str, Any], *, event_id: str | None = None, at: datetime = NOW,
             correlation: str | None = "corr-analytics-1") -> dict[str, Any]:  # fmt: skip
    return {
        "event_id": event_id or str(uuid.uuid4()), "type": type_, "version": 1, "tenant_id": tenant,
        "correlation_id": correlation, "occurred_at": at.isoformat(), "data": data,
    }  # fmt: skip


def occurrence(ids: Ids, day: date, status: str = "DONE", version: int = 2, *, hour: int | None = 9, tz: str | None = TZ,
               sv: str | None = None, late: bool = False, at: datetime | None = None, event_id: str | None = None,
               user: str | None = None, habit: str | None = None, tenant: str | None = None) -> dict[str, Any]:  # fmt: skip
    """An ``activity.occurrence.*`` envelope. ``hour`` is the LOCAL completion hour (DONE only)."""
    completed = None
    if status == "DONE":
        from zoneinfo import ZoneInfo

        completed = datetime(
            day.year, day.month, day.day, hour or 9, 0, tzinfo=ZoneInfo(tz or "UTC")
        ).astimezone(UTC)
    kind = "missed" if status == "MISSED" else ("corrected" if version > 2 else "completed")
    data = {
        "occurrence_id": str(uuid.uuid4()), "habit_id": habit or ids.habit, "user_id": user or ids.user,
        "local_date": day.isoformat(), "status": status, "previous_status": "OPEN" if kind != "corrected" else "MISSED",
        "progress_value": "1.000", "target_value": "1.000", "state_version": version,
        "completed_at": completed.isoformat() if completed else None,
        "closes_at": (datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)).isoformat(), "late": late,
        "cause": "MANUAL_LOG" if status == "DONE" else "AUTO_CLOSED",
        "schedule_version_id": sv or ids.version, "timezone": tz,
    }  # fmt: skip
    return envelope(
        tenant or ids.tenant,
        f"activity.occurrence.{kind}",
        data,
        event_id=event_id,
        at=at or (completed or NOW),
    )


def schedule_version(ids: Ids, number: int = 1, *, tz: str = TZ, effective: datetime | None = None, superseded: list[str] | None = None,
                     version_id: str | None = None, user: str | bool | None = True) -> dict[str, Any]:  # fmt: skip
    effective = effective or datetime(2026, 11, 1, tzinfo=UTC)
    data: dict[str, Any] = {
        "habit_id": ids.habit, "schedule_version_id": version_id or ids.version, "version_number": number, "frequency": "DAILY",
        "weekdays": [1, 2, 3, 4, 5, 6, 7], "window_start": "07:00:00", "window_end": "21:00:00", "timezone": tz,
        "effective_from": effective.date().isoformat(), "effective_from_utc": effective.isoformat(),
        "superseded_version_ids": superseded or [],
    }  # fmt: skip
    if user:
        data["user_id"] = ids.user
    return envelope(ids.tenant, "activity.schedule.version_created", data)


def habit_created(ids: Ids, unit: str = "times", target: float = 1) -> dict[str, Any]:
    return envelope(ids.tenant, "activity.habit.created", {"habit_id": ids.habit, "user_id": ids.user, "unit": unit,
                    "target_value": target, "integration_metric": None, "status": "ACTIVE"})  # fmt: skip


def participation(tenant: str, user: str, challenge: str, version: int, *, kind: str = "progressed", progress: int = 0,
                  status: str = "ACTIVE", owner: str | None = None, visibility: str = "PUBLIC", target: int = 5,
                  finalized: bool = False, reconciled: bool = False, pid: str | None = None) -> dict[str, Any]:  # fmt: skip
    data = {
        "participation_id": pid or str(uuid.uuid4()), "challenge_id": challenge, "owner_tenant_id": owner or tenant,
        "tenant_id": tenant, "user_id": user, "habit_id": str(uuid.uuid4()), "visibility": visibility, "target_value": target,
        "status": status, "progress": progress, "joined_at": NOW.isoformat(), "completed_at": None,
        "finalized_at": NOW.isoformat() if finalized else None, "reconciled": reconciled, "entity_version": version,
    }  # fmt: skip
    return envelope(tenant, f"challenge.participation.{kind}", data)


def challenge_created(
    owner: str, challenge: str, version: int = 1, visibility: str = "PUBLIC", target: int = 5
) -> dict[str, Any]:
    return envelope(owner, "challenge.challenge.created", {"challenge_id": challenge, "owner_tenant_id": owner,
                    "visibility": visibility, "target_value": target, "starts_on": "2026-12-01", "ends_on": "2026-12-31",
                    "community_id": None, "entity_version": version})  # fmt: skip
