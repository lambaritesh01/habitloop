"""Activity Service business logic.

Scheduling mathematics (time zones, DST, effective boundaries) lives in :mod:`schedule`. The state
machine, idempotency, concurrency control and event persistence live in PostgreSQL functions
(migration 0002); this layer validates input, computes instants, and maps database errors to
problem responses. The runtime database role cannot write tables directly.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from habitloop_common.auth import Principal
from habitloop_common.clock import Clock
from habitloop_common.database import Database
from habitloop_common.errors import ProblemError
from habitloop_common.logging import audit, correlation_id_var
from habitloop_common.metrics import Metrics
from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from . import schedule as sched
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

# SQLSTATE -> (HTTP status, code, message). Raised by the PL/pgSQL functions in migration 0002.
DB_ERRORS: dict[str, tuple[int, str, str]] = {
    "HL204": (404, "NOT_FOUND", "Not found"),
    "HL205": (409, "HABIT_ARCHIVED", "The habit is archived"),
    "HL206": (422, "EVENT_IN_FUTURE", "Activity cannot be recorded in the future"),
    "HL207": (404, "NO_SCHEDULED_OCCURRENCE", "No scheduled occurrence exists at that time"),
    "HL208": (
        409,
        "IDEMPOTENCY_KEY_REUSED",
        "This Idempotency-Key was used with a different request",
    ),
    "HL209": (409, "ALREADY_DONE", "A completed occurrence cannot be marked missed"),
    "HL210": (
        422,
        "VALUE_INVALID",
        "A positive value is required (it may be omitted only when the target is 1)",
    ),
    "HL211": (409, "EFFECTIVE_DATE_INVALID", "A schedule change must take effect in the future"),
    "HL220": (409, "SCHEDULE_UNCHANGED", "The schedule is identical to the one in force"),
    "HL223": (
        409,
        "SCHEDULE_VERSION_CONFLICT",
        "The schedule changed since the version this request was based on",
    ),
    "HL224": (
        409,
        "OPERATION_ID_REUSED",
        "This operation identifier was already used for a different schedule",
    ),
    "HL221": (409, "OCCURRENCE_NOT_STARTED", "The occurrence has not started yet"),
    "HL222": (
        409,
        "CORRECTION_WINDOW_CLOSED",
        "The 24-hour correction window for this occurrence has closed",
    ),
}


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


class ActivityService:
    def __init__(self, db: Database, clock: Clock, metrics: Metrics) -> None:
        self._db = db
        self._clock = clock
        self._metrics = metrics

    # ---- plumbing ------------------------------------------------------------------------------
    @contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except DBAPIError as exc:
            # The SQLSTATE decides: psycopg classifies some custom (HL...) states as operational errors,
            # so business rejections must be recognised BEFORE the "dependency down" fallback.
            state = _sqlstate(exc)
            if state in DB_ERRORS:
                status, code, message = DB_ERRORS[state]
                titles = {404: "Not Found", 409: "Conflict", 422: "Unprocessable Entity"}
                raise ProblemError(status, titles[status], message, code=code) from exc
            if isinstance(exc, OperationalError | InterfaceError):
                audit("dependency.error", dependency="database", error_type=type(exc).__name__)
                self._metrics.emit("DependencyError", Dependency="database")
                raise ProblemError(
                    503,
                    "Service Unavailable",
                    "A required dependency is unavailable",
                    code="DEPENDENCY",
                ) from exc
            raise

    @staticmethod
    def _correlation() -> str:
        return correlation_id_var.get()

    @staticmethod
    def _version_out(row: RowMapping) -> ScheduleVersionOut:
        data = dict(row)
        data["superseded"] = data.pop("superseded_at") is not None
        return ScheduleVersionOut(**data)

    def _habit_out(self, conn: Connection, habit: RowMapping, now: datetime) -> HabitOut:
        versions = (
            conn.execute(
                text(
                    "SELECT id, version_number, frequency, weekdays, window_start, window_end, timezone, "
                    "effective_from, effective_from_utc, created_at, created_by_source, superseded_at "
                    "FROM activity.habit_schedule_versions WHERE habit_id = :h "
                    "ORDER BY effective_from_utc"
                ),
                {"h": habit["id"]},
            )
            .mappings()
            .all()
        )
        live = [v for v in versions if v["superseded_at"] is None]
        current = [v for v in live if v["effective_from_utc"] <= now]
        pending = [v for v in live if v["effective_from_utc"] > now]
        return HabitOut(
            **dict(habit),
            schedule=self._version_out(current[-1]) if current else None,
            pending_schedule=self._version_out(pending[0]) if pending else None,
        )

    def _load_habit(self, conn: Connection, habit_id: uuid.UUID) -> RowMapping:
        row = (
            conn.execute(
                text(
                    "SELECT id, name, description, unit, target_value, integration_metric, status, "
                    "created_at, updated_at, archived_at FROM activity.habits WHERE id = :id"
                ),
                {"id": habit_id},
            )
            .mappings()
            .first()
        )
        if row is None:  # also the answer for another tenant's or another user's habit (RLS)
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        return row

    # ---- habits ---------------------------------------------------------------------------------
    def create_habit(self, principal: Principal, body: HabitCreate) -> HabitOut:
        now = self._clock.now()
        schedule = body.schedule.to_schedule()
        tz = ZoneInfo(schedule.timezone)
        effective_from, effective_utc = sched.first_version_effective(now, tz)
        rows = sched.occurrence_rows(
            schedule,
            effective_from=effective_from,
            next_effective_utc=None,
            from_date=effective_from,
            to_date=effective_from + timedelta(days=sched.HORIZON_DAYS - 1),
        )
        with self._guard(), self._db.tenant(principal) as conn:
            created = conn.execute(
                text(
                    "SELECT out_habit_id FROM activity.create_habit(:name, :description, :unit, "
                    ":target, :metric, :frequency, CAST(:weekdays AS smallint[]), :ws, :we, :tz, "
                    ":effective_from, :effective_utc, CAST(:rows AS jsonb), :corr, :now)"
                ),
                {
                    "name": body.name,
                    "description": body.description,
                    "unit": body.unit,
                    "target": body.target_value,
                    "metric": body.integration_metric,
                    "frequency": schedule.frequency,
                    "weekdays": list(schedule.weekdays),
                    "ws": schedule.window_start,
                    "we": schedule.window_end,
                    "tz": schedule.timezone,
                    "effective_from": effective_from,
                    "effective_utc": effective_utc,
                    "rows": json.dumps(rows),
                    "corr": self._correlation(),
                    "now": now,
                },
            ).one()
            out = self._habit_out(conn, self._load_habit(conn, created.out_habit_id), now)
        audit("habit.created", habit_id=str(out.id), user_id=str(principal.user_id))
        self._metrics.emit("HabitCreated")
        return out

    def list_habits(self, principal: Principal, status: str) -> list[HabitOut]:
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            habits = (
                conn.execute(
                    text(
                        "SELECT id, name, description, unit, target_value, integration_metric, status, "
                        "created_at, updated_at, archived_at FROM activity.habits "
                        "WHERE (:status = 'ALL' OR status = :status) ORDER BY created_at, id"
                    ),
                    {"status": status},
                )
                .mappings()
                .all()
            )
            return [self._habit_out(conn, h, now) for h in habits]

    def get_habit(self, principal: Principal, habit_id: uuid.UUID) -> HabitOut:
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            return self._habit_out(conn, self._load_habit(conn, habit_id), now)

    def update_habit(self, principal: Principal, habit_id: uuid.UUID, body: HabitPatch) -> HabitOut:
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            current = self._load_habit(conn, habit_id)
            provided = body.model_fields_set
            conn.execute(
                text(
                    "SELECT * FROM activity.update_habit(:id, :name, :description, :unit, :corr, :now)"
                ),
                {
                    "id": habit_id,
                    "name": body.name if "name" in provided else current["name"],
                    "description": body.description
                    if "description" in provided
                    else current["description"],
                    "unit": body.unit if "unit" in provided else current["unit"],
                    "corr": self._correlation(),
                    "now": now,
                },
            )
            return self._habit_out(conn, self._load_habit(conn, habit_id), now)

    def archive_habit(self, principal: Principal, habit_id: uuid.UUID) -> HabitOut:
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            conn.execute(
                text("SELECT * FROM activity.archive_habit(:id, :corr, :now)"),
                {"id": habit_id, "corr": self._correlation(), "now": now},
            )
            out = self._habit_out(conn, self._load_habit(conn, habit_id), now)
        audit("habit.archived", habit_id=str(habit_id), user_id=str(principal.user_id))
        return out

    # ---- schedule versions --------------------------------------------------------------------------
    def list_versions(self, principal: Principal, habit_id: uuid.UUID) -> list[ScheduleVersionOut]:
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            rows = (
                conn.execute(
                    text(
                        "SELECT id, version_number, frequency, weekdays, window_start, window_end, "
                        "timezone, effective_from, effective_from_utc, created_at, created_by_source, superseded_at "
                        "FROM activity.habit_schedule_versions WHERE habit_id = :h ORDER BY version_number"
                    ),
                    {"h": habit_id},
                )
                .mappings()
                .all()
            )
        return [self._version_out(r) for r in rows]

    def change_schedule(
        self,
        principal: Principal,
        habit_id: uuid.UUID,
        body: ScheduleIn,
        *,
        expected_version: int | None = None,
        operation_id: uuid.UUID | None = None,
        source: str = "USER",
    ) -> tuple[ScheduleVersionOut, bool]:
        """Create a new immutable version effective at the next local midnight (see schedule.py).

        ``expected_version`` (atomic, evaluated by the database under the habit row lock) and
        ``operation_id`` (idempotency: a repeat returns the version it created, ``replayed=True``)
        are optional extensions used by the Recommendation Service."""
        now = self._clock.now()
        schedule = body.to_schedule()
        new_tz = ZoneInfo(schedule.timezone)
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            current = conn.execute(
                text(
                    "SELECT timezone FROM activity.habit_schedule_versions WHERE habit_id = :h "
                    "AND superseded_at IS NULL AND effective_from_utc <= :now "
                    "ORDER BY effective_from_utc DESC LIMIT 1"
                ),
                {"h": habit_id, "now": now},
            ).first()
            current_tz = ZoneInfo(current.timezone) if current else new_tz
            effective_from, effective_utc = sched.edit_version_effective(now, current_tz, new_tz)
            rows = sched.occurrence_rows(
                schedule,
                effective_from=effective_from,
                next_effective_utc=None,
                from_date=effective_from,
                to_date=effective_from + timedelta(days=sched.HORIZON_DAYS - 1),
            )
            created = conn.execute(
                text(
                    "SELECT out_version_id, out_replayed FROM activity.add_schedule_version(:id, :frequency, "
                    "CAST(:weekdays AS smallint[]), :ws, :we, :tz, :effective_from, :effective_utc, "
                    "CAST(:rows AS jsonb), :corr, :now, :expected, :op, :source)"
                ),
                {
                    "id": habit_id,
                    "frequency": schedule.frequency,
                    "weekdays": list(schedule.weekdays),
                    "ws": schedule.window_start,
                    "we": schedule.window_end,
                    "tz": schedule.timezone,
                    "effective_from": effective_from,
                    "effective_utc": effective_utc,
                    "rows": json.dumps(rows),
                    "corr": self._correlation(),
                    "now": now,
                    "expected": expected_version,
                    "op": operation_id,
                    "source": source,
                },
            ).one()
            version = (
                conn.execute(
                    text(
                        "SELECT id, version_number, frequency, weekdays, window_start, window_end, "
                        "timezone, effective_from, effective_from_utc, created_at, created_by_source, superseded_at "
                        "FROM activity.habit_schedule_versions WHERE id = :v"
                    ),
                    {"v": created.out_version_id},
                )
                .mappings()
                .one()
            )
        if not created.out_replayed:
            audit(
                "schedule.version_created",
                habit_id=str(habit_id),
                user_id=str(principal.user_id),
                source=source,
            )
        return self._version_out(version), bool(created.out_replayed)

    # ---- occurrences -----------------------------------------------------------------------------------
    @staticmethod
    def _occurrence_out(row: RowMapping) -> OccurrenceOut:
        return OccurrenceOut(**dict(row))

    _OCC_COLS = (
        "id, habit_id, schedule_version_id, local_date, window_start_utc, window_end_utc, closes_at, "
        "late_deadline, target_value, progress_value, status, missed_reason, late, completed_at, "
        "state_version"
    )

    def list_occurrences(
        self, principal: Principal, habit_id: uuid.UUID, start: date | None, end: date | None
    ) -> list[OccurrenceOut]:
        now = self._clock.now()
        start = start or (now - timedelta(days=7)).date()
        end = end or (now + timedelta(days=sched.HORIZON_DAYS)).date()
        if end < start or (end - start).days > 366:
            raise ProblemError(
                422, "Unprocessable Entity", "Date range must be ascending and at most 366 days",
                code="RANGE_INVALID",
            )  # fmt: skip
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            rows = (
                conn.execute(
                    text(
                        f"SELECT {self._OCC_COLS} FROM activity.occurrences "  # noqa: S608
                        "WHERE habit_id = :h AND local_date BETWEEN :s AND :e ORDER BY local_date"
                    ),
                    {"h": habit_id, "s": start, "e": end},
                )
                .mappings()
                .all()
            )
        return [self._occurrence_out(r) for r in rows]

    def today(self, principal: Principal) -> list[OccurrenceOut]:
        """Occurrences whose local day contains the current instant (each in its own habit's zone)."""
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            rows = (
                conn.execute(
                    text(
                        f"SELECT {self._OCC_COLS} FROM activity.occurrences "  # noqa: S608
                        "WHERE day_start_utc <= :now AND :now < closes_at ORDER BY habit_id"
                    ),
                    {"now": now},
                )
                .mappings()
                .all()
            )
        return [self._occurrence_out(r) for r in rows]

    def get_occurrence(self, principal: Principal, occurrence_id: uuid.UUID) -> OccurrenceOut:
        with self._guard(), self._db.tenant(principal) as conn:
            row = self._load_occurrence(conn, occurrence_id)
        return self._occurrence_out(row)

    def _load_occurrence(self, conn: Connection, occurrence_id: uuid.UUID) -> RowMapping:
        row = (
            conn.execute(
                text(f"SELECT {self._OCC_COLS} FROM activity.occurrences WHERE id = :id"),  # noqa: S608
                {"id": occurrence_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        return row

    # ---- activity logging --------------------------------------------------------------------------------
    def log_activity(
        self, principal: Principal, habit_id: uuid.UUID, body: LogCreate, idempotency_key: str
    ) -> LogResult:
        now = self._clock.now()  # ingestion time is always server-controlled
        event_time = body.logged_at.astimezone(now.tzinfo) if body.logged_at else now
        fingerprint = hashlib.sha256(
            "|".join(
                [
                    str(habit_id),
                    body.logged_at.isoformat() if body.logged_at else "-",
                    str(body.value) if body.value is not None else "-",
                    body.note or "",
                ]
            ).encode()
        ).hexdigest()
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            res = conn.execute(
                text(
                    "SELECT * FROM activity.log_activity(:habit, :event_time, :value, 'MANUAL', :key, "
                    ":fingerprint, :note, NULL, :ingested_at, :corr)"
                ),
                {
                    "habit": habit_id,
                    "event_time": event_time,
                    "value": body.value,
                    "key": idempotency_key,
                    "fingerprint": fingerprint,
                    "note": body.note,
                    "ingested_at": now,
                    "corr": self._correlation(),
                },
            ).one()
            occurrence = self._occurrence_out(self._load_occurrence(conn, res.out_occurrence_id))
            log_row = (
                conn.execute(
                    text(
                        "SELECT id, habit_id, occurrence_id, source, value, event_time, ingested_at, note "
                        "FROM activity.activity_logs WHERE id = :id"
                    ),
                    {"id": res.out_log_id},
                )
                .mappings()
                .one()
            )
        if res.out_duplicate:
            audit(
                "activity.duplicate_ignored", habit_id=str(habit_id), user_id=str(principal.user_id)
            )
            self._metrics.emit("DuplicateLogIgnored")
        else:
            audit(
                "activity.logged", habit_id=str(habit_id), user_id=str(principal.user_id),
                transition=res.out_transition,
            )  # fmt: skip
            self._metrics.emit("ActivityLogged")
            if res.out_transition == "COMPLETED":
                self._metrics.emit("OccurrenceCompleted")
            elif res.out_transition == "CORRECTED":
                self._metrics.emit("LateCorrection")
        return LogResult(
            log=LogOut(**dict(log_row)),
            occurrence=occurrence,
            duplicate=res.out_duplicate,
            transition=res.out_transition,
        )

    def mark_missed(self, principal: Principal, occurrence_id: uuid.UUID) -> MissedResult:
        now = self._clock.now()
        with self._guard(), self._db.tenant(principal) as conn:
            res = conn.execute(
                text("SELECT * FROM activity.mark_missed(:id, :now, :corr)"),
                {"id": occurrence_id, "now": now, "corr": self._correlation()},
            ).one()
            occurrence = self._occurrence_out(self._load_occurrence(conn, occurrence_id))
        if res.out_changed:
            audit("occurrence.marked_missed", occurrence_id=str(occurrence_id))
            self._metrics.emit("OccurrenceMissed")
        return MissedResult(occurrence=occurrence, changed=res.out_changed)

    def list_logs(
        self, principal: Principal, habit_id: uuid.UUID, before: datetime | None, limit: int
    ) -> list[LogOut]:
        with self._guard(), self._db.tenant(principal) as conn:
            self._load_habit(conn, habit_id)
            rows = (
                conn.execute(
                    text(
                        "SELECT id, habit_id, occurrence_id, source, value, event_time, ingested_at, note "
                        "FROM activity.activity_logs WHERE habit_id = :h "
                        "AND (CAST(:before AS timestamptz) IS NULL OR event_time < :before) "
                        "ORDER BY event_time DESC, id LIMIT :limit"
                    ),
                    {"h": habit_id, "before": before, "limit": limit},
                )
                .mappings()
                .all()
            )
        return [LogOut(**dict(r)) for r in rows]


def idempotency_key_error(code: str, detail: str) -> ProblemError:
    return ProblemError(400, "Bad Request", detail, code=code)
