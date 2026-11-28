"""Activity Service HTTP API (``/api/activity/v1``). Every endpoint needs a verified Bearer token;
habits are private to their owner (tenant AND user), administrators included."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from habitloop_common.auth import Principal, get_principal
from habitloop_common.errors import ProblemError

from .schemas import (
    HabitCreate,
    HabitOut,
    HabitPatch,
    LogCreate,
    LogOut,
    LogResult,
    MissedResult,
    OccurrenceOut,
    ScheduleIn,
    ScheduleVersionOut,
)
from .service import ActivityService, idempotency_key_error

router = APIRouter(prefix="/api/activity/v1")

_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant/user override attempt"},
    404: {**_PROBLEM, "description": "Not found (also for another user's or tenant's resources)"},
}


def _service(request: Request) -> ActivityService:
    service: ActivityService | None = getattr(request.app.state, "activity_service", None)
    if service is None:  # database not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


Svc = Annotated[ActivityService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]


@router.post(
    "/habits",
    status_code=201,
    response_model=HabitOut,
    tags=["habits"],
    summary="Create a habit with its first schedule version",
    responses={**_AUTH, 422: {**_PROBLEM, "description": "Invalid habit, target or schedule"}},
)
def create_habit(body: HabitCreate, principal: Caller, svc: Svc) -> HabitOut:
    return svc.create_habit(principal, body)


@router.get("/habits", response_model=list[HabitOut], tags=["habits"],
            summary="List the caller's own habits", responses=_AUTH)  # fmt: skip
def list_habits(
    principal: Caller, svc: Svc, status: Literal["ACTIVE", "ARCHIVED", "ALL"] = "ACTIVE"
) -> list[HabitOut]:
    return svc.list_habits(principal, status)


@router.get("/habits/{habit_id}", response_model=HabitOut, tags=["habits"],
            summary="Retrieve one of the caller's habits", responses=_AUTH)  # fmt: skip
def get_habit(habit_id: uuid.UUID, principal: Caller, svc: Svc) -> HabitOut:
    return svc.get_habit(principal, habit_id)


@router.patch(
    "/habits/{habit_id}",
    response_model=HabitOut,
    tags=["habits"],
    summary="Update name, description or unit (the target is fixed at creation)",
    responses={**_AUTH, 409: {**_PROBLEM, "description": "Habit archived (HABIT_ARCHIVED)"}},
)
def update_habit(habit_id: uuid.UUID, body: HabitPatch, principal: Caller, svc: Svc) -> HabitOut:
    return svc.update_habit(principal, habit_id, body)


@router.post(
    "/habits/{habit_id}/archive",
    response_model=HabitOut,
    tags=["habits"],
    summary="Archive a habit (idempotent); closed occurrences and all logs are preserved",
    responses=_AUTH,
)
def archive_habit(habit_id: uuid.UUID, principal: Caller, svc: Svc) -> HabitOut:
    return svc.archive_habit(principal, habit_id)


@router.patch(
    "/habits/{habit_id}/schedule",
    response_model=ScheduleVersionOut,
    tags=["schedule"],
    summary="Create a new immutable schedule version effective at the next local midnight",
    description=(
        "The boundary is the next local midnight of the time zone currently in force; the new "
        "version starts on the first local date of ITS zone beginning at or after that instant. "
        "Several edits before the boundary: the latest replaces earlier pending versions (kept in "
        "history, marked superseded). Today's occurrence and all history are untouched."
    ),
    responses={
        **_AUTH,
        409: {
            **_PROBLEM,
            "description": "SCHEDULE_UNCHANGED, HABIT_ARCHIVED, SCHEDULE_VERSION_CONFLICT "
            "(the schedule changed since Expected-Schedule-Version) or OPERATION_ID_REUSED",
        },
        422: {**_PROBLEM, "description": "Invalid schedule"},
    },
)
def change_schedule(
    habit_id: uuid.UUID,
    body: ScheduleIn,
    principal: Caller,
    svc: Svc,
    response: Response,
    expected_version: Annotated[
        int | None,
        Header(
            alias="Expected-Schedule-Version",
            ge=1,
            description="Optional atomic precondition: the highest live (including pending) version "
            "number the caller based this change on; a mismatch is 409 SCHEDULE_VERSION_CONFLICT",
        ),
    ] = None,
    idempotency_key: Annotated[
        uuid.UUID | None,
        Header(
            alias="Idempotency-Key",
            description="Optional UUID. A repeat returns the version the first request created "
            "(response header Idempotent-Replay: true) instead of creating another",
        ),
    ] = None,
    schedule_source: Annotated[
        Literal["USER", "RECOMMENDATION"], Header(alias="X-Schedule-Source")
    ] = "USER",
) -> ScheduleVersionOut:
    version, replayed = svc.change_schedule(
        principal,
        habit_id,
        body,
        expected_version=expected_version,
        operation_id=idempotency_key,
        source=schedule_source,
    )
    if replayed:
        response.headers["Idempotent-Replay"] = "true"
    return version


@router.get("/habits/{habit_id}/schedule-versions", response_model=list[ScheduleVersionOut],
            tags=["schedule"], summary="Schedule history, including superseded versions",
            responses=_AUTH)  # fmt: skip
def list_versions(habit_id: uuid.UUID, principal: Caller, svc: Svc) -> list[ScheduleVersionOut]:
    return svc.list_versions(principal, habit_id)


@router.get(
    "/habits/{habit_id}/occurrences",
    response_model=list[OccurrenceOut],
    tags=["occurrences"],
    summary="Scheduled occurrences between two local dates (default: 7 days back, 14 ahead)",
    responses=_AUTH,
)
def list_occurrences(
    habit_id: uuid.UUID,
    principal: Caller,
    svc: Svc,
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> list[OccurrenceOut]:
    return svc.list_occurrences(principal, habit_id, from_date, to_date)


@router.get("/occurrences/today", response_model=list[OccurrenceOut], tags=["occurrences"],
            summary="Occurrences whose local day contains now", responses=_AUTH)  # fmt: skip
def occurrences_today(principal: Caller, svc: Svc) -> list[OccurrenceOut]:
    return svc.today(principal)


@router.get("/occurrences/{occurrence_id}", response_model=OccurrenceOut, tags=["occurrences"],
            summary="One occurrence", responses=_AUTH)  # fmt: skip
def get_occurrence(occurrence_id: uuid.UUID, principal: Caller, svc: Svc) -> OccurrenceOut:
    return svc.get_occurrence(principal, occurrence_id)


@router.post(
    "/occurrences/{occurrence_id}/missed",
    response_model=MissedResult,
    tags=["occurrences"],
    summary="Explicitly mark an open occurrence missed (idempotent)",
    description="OPEN -> MISSED. A DONE occurrence can never be marked missed (409 ALREADY_DONE). "
    "A MISSED occurrence can still be corrected to DONE by a later eligible log.",
    responses={
        **_AUTH,
        409: {**_PROBLEM, "description": "ALREADY_DONE or OCCURRENCE_NOT_STARTED"},
    },
)
def mark_missed(occurrence_id: uuid.UUID, principal: Caller, svc: Svc) -> MissedResult:
    return svc.mark_missed(principal, occurrence_id)


@router.post(
    "/habits/{habit_id}/logs",
    status_code=201,
    response_model=LogResult,
    tags=["logs"],
    summary="Record activity manually (idempotent via the Idempotency-Key header)",
    description=(
        "The EVENT time (`logged_at`, default now) selects the occurrence; the server-side INGESTION "
        "time decides whether the 24-hour correction window after the occurrence's `closes_at` has "
        "passed. Reaching the target makes the occurrence DONE (no fractional credit); a log on a "
        "MISSED occurrence inside the window corrects it to DONE. Repeating a request with the same "
        "key returns the original result (200, duplicate=true); the same key with a different request "
        "is 409 IDEMPOTENCY_KEY_REUSED."
    ),
    responses={
        **_AUTH,
        200: {"description": "Duplicate of an earlier request; nothing changed"},
        400: {**_PROBLEM, "description": "Idempotency-Key missing or malformed"},
        409: {
            **_PROBLEM,
            "description": "CORRECTION_WINDOW_CLOSED, IDEMPOTENCY_KEY_REUSED, HABIT_ARCHIVED",
        },
        422: {**_PROBLEM, "description": "Validation, EVENT_IN_FUTURE or VALUE_INVALID"},
    },
)
def log_activity(
    habit_id: uuid.UUID,
    body: LogCreate,
    principal: Caller,
    svc: Svc,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> LogResult:
    if idempotency_key is None:
        raise idempotency_key_error(
            "IDEMPOTENCY_KEY_REQUIRED", "The Idempotency-Key header is required"
        )
    if not _KEY_RE.match(idempotency_key):
        raise idempotency_key_error(
            "IDEMPOTENCY_KEY_INVALID",
            "Idempotency-Key must be 8-128 characters of A-Z a-z 0-9 . _ : -",
        )
    result = svc.log_activity(principal, habit_id, body, idempotency_key)
    if result.duplicate:
        response.status_code = 200
    return result


@router.get("/habits/{habit_id}/logs", response_model=list[LogOut], tags=["logs"],
            summary="Activity history of a habit, newest first", responses=_AUTH)  # fmt: skip
def list_logs(
    habit_id: uuid.UUID,
    principal: Caller,
    svc: Svc,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[LogOut]:
    return svc.list_logs(principal, habit_id, before, limit)
