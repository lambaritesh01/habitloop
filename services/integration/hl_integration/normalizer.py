"""Validate, enrich and normalise a stored partner event into a trusted Activity log.

``Processor.process(envelope)`` is the single code path used by the Lambda entry point
(``lambda_handler``), the local relay transport and the tests. Responsibilities, in order:

1. validate the ``integration.event.received`` envelope (type, version, identifiers); an unusable
   envelope carries no trusted reference, so it is reported as ``INVALID_ENVELOPE`` and consumed
   (retrying cannot help);
2. re-read the TRUSTED raw record (tenant, user, habit, connection status, habit unit, trusted
   ingestion time) and check the envelope's claims against it - the envelope can never change
   identity or timing;
3. skip work already finished (``DUPLICATE``): the first recorded outcome wins;
4. refuse a revoked connection, then validate the partner payload (quantity, unit, timestamp). A
   business-invalid event is recorded as ``REJECTED`` with a reason code - never silently dropped,
   never retried;
5. normalise to the internal Activity contract (``activity.apply_integration_log``): event time
   selects the occurrence, the ORIGINAL ingestion time (not the execution time) enforces the
   correction deadline, the idempotency key is derived from the raw event id, so repeated or
   concurrent processing adds no second log and no second transition;
6. record the outcome in a SEPARATE transaction. There is no dual write: the Activity commit is the
   commit point, and a crash before step 6 only means the next attempt re-submits the same
   idempotent log and then records the outcome.

Error classes: invalid envelope / business-invalid event / Activity rule refusal = permanent
(``REJECTED``); database or dependency failure = transient (attempt recorded, ``TransientError``
raised so the delivery layer retries, ``DEAD`` after ``max_attempts`` and then only an operator
replay revives it).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from habitloop_common.clock import Clock
from habitloop_common.database import Database
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .events import EventReceivedData
from .schemas import PartnerEvent

log = logging.getLogger("habitloop.integration.normalizer")

FUTURE_TOLERANCE = timedelta(minutes=2)  # the same tolerance Activity applies to manual logs
ACTIVITY_REFUSALS: dict[str, str] = {
    "HL204": "HABIT_NOT_FOUND",
    "HL205": "HABIT_ARCHIVED",
    "HL206": "TIME_IN_FUTURE",
    "HL207": "NO_OCCURRENCE",
    "HL208": "IDEMPOTENCY_CONFLICT",
    "HL210": "VALUE_INVALID",
    "HL222": "CORRECTION_WINDOW_CLOSED",
}


class TransientError(Exception):
    """A temporary failure: the attempt was recorded and the delivery layer should deliver again."""


class Crash(BaseException):
    """Raised by tests inside ``after_activity`` to prove interruption safety."""


@dataclass(frozen=True)
class RawEvent:
    id: uuid.UUID
    connection_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    habit_id: uuid.UUID
    partner_code: str
    external_event_id: str
    payload: dict[str, Any]
    ingested_at: datetime
    correlation_id: str | None
    status: str
    attempts: int
    connection_status: str
    habit_unit: str | None
    habit_target: Decimal | None


@dataclass(frozen=True)
class ActivityResult:
    log_id: uuid.UUID
    duplicate: bool
    status: str
    transition: str


@dataclass(frozen=True)
class Outcome:
    kind: str  # PROCESSED | REJECTED | DUPLICATE | INVALID_ENVELOPE | DEAD
    code: str | None = None
    raw_event_id: uuid.UUID | None = None
    activity_status: str | None = None


class WorkerRepository:
    """The worker role's database access: five Integration functions and one Activity function."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get_event(self, raw_id: uuid.UUID) -> RawEvent | None:
        with self._db.system() as conn:
            row = (
                conn.execute(text("SELECT * FROM integration.worker_get_event(:i)"), {"i": raw_id})
                .mappings()
                .first()
            )
        if row is None:
            return None
        r = {k.removeprefix("out_"): v for k, v in dict(row).items()}
        return RawEvent(
            id=r["id"],
            connection_id=r["connection_id"],
            tenant_id=r["tenant_id"],
            user_id=r["user_id"],
            habit_id=r["habit_id"],
            partner_code=r["partner_code"],
            external_event_id=r["external_event_id"],
            payload=r["payload"],
            ingested_at=r["ingested_at"],
            correlation_id=r["correlation_id"],
            status=r["status"],
            attempts=r["attempts"],
            connection_status=r["connection_status"],
            habit_unit=r["habit_unit"],
            habit_target=r["habit_target"],
        )

    def record_outcome(
        self,
        raw_id: uuid.UUID,
        status: str,
        code: str,
        log_id: uuid.UUID | None,
        activity_status: str | None,
        now: datetime,
    ) -> None:
        with self._db.system() as conn:
            conn.execute(
                text("SELECT integration.worker_record_outcome(:i, :s, :c, :l, :a, :now)"),
                {
                    "i": raw_id,
                    "s": status,
                    "c": code,
                    "l": log_id,
                    "a": activity_status,
                    "now": now,
                },
            )

    def record_failure(
        self, raw_id: uuid.UUID, error: str, now: datetime, max_attempts: int
    ) -> int:
        with self._db.system() as conn:
            attempts = conn.execute(
                text("SELECT integration.worker_record_failure(:i, :e, :now, :m)"),
                {"i": raw_id, "e": error, "now": now, "m": max_attempts},
            ).scalar_one()
        return int(attempts or 0)

    def apply_activity_log(
        self, ev: RawEvent, event: PartnerEvent, correlation: str | None
    ) -> ActivityResult:
        fingerprint = hashlib.sha256(
            f"{ev.habit_id}|{event.occurred_at.isoformat()}|{event.value}".encode()
        ).hexdigest()
        with self._db.system() as conn:
            row = conn.execute(
                text(
                    "SELECT out_log_id, out_duplicate, out_status, out_transition"
                    " FROM activity.apply_integration_log("
                    ":t, :u, :h, :et, :v, :k, :f, :x, :ing, :corr)"
                ),
                {
                    "t": ev.tenant_id, "u": ev.user_id, "h": ev.habit_id, "et": event.occurred_at,
                    "v": event.value, "k": f"integration:{ev.id}", "f": fingerprint,
                    "x": ev.external_event_id[:128], "ing": ev.ingested_at, "corr": correlation,
                },
            ).one()  # fmt: skip
        return ActivityResult(row[0], bool(row[1]), str(row[2]), str(row[3]))


def _payload_code(exc: ValidationError) -> str:
    field = str(exc.errors()[0]["loc"][0]) if exc.errors() and exc.errors()[0]["loc"] else ""
    return {
        "value": "VALUE_INVALID",
        "unit": "UNIT_INVALID",
        "occurred_at": "TIME_INVALID",
        "event_type": "UNSUPPORTED_TYPE",
    }.get(field, "SCHEMA_INVALID")


class Processor:
    def __init__(
        self,
        repo: WorkerRepository,
        clock: Clock,
        *,
        max_attempts: int = 5,
        after_activity: Callable[[], None] | None = None,
    ) -> None:
        self._repo = repo
        self._clock = clock
        self._max = max_attempts
        self._after_activity = (
            after_activity  # test hook: crash after the Activity commit, before the outcome
        )

    def process(self, envelope: dict[str, Any]) -> Outcome:
        try:
            if envelope.get("type") != "integration.event.received" or envelope.get("version") != 1:
                return Outcome("INVALID_ENVELOPE", "UNSUPPORTED_ENVELOPE")
            claim = EventReceivedData.model_validate(envelope.get("data"))
            tenant = uuid.UUID(str(envelope["tenant_id"]))
        except (ValidationError, ValueError, KeyError, TypeError):
            return Outcome("INVALID_ENVELOPE", "MALFORMED_ENVELOPE")
        correlation = envelope.get("correlation_id")
        try:
            ev = self._repo.get_event(claim.raw_event_id)
        except DBAPIError as exc:
            raise TransientError(type(exc).__name__) from exc
        if ev is None:
            return Outcome("INVALID_ENVELOPE", "UNKNOWN_RAW_EVENT", claim.raw_event_id)
        try:
            return self._process(ev, claim, tenant, correlation)
        except DBAPIError as exc:
            return self._transient(
                ev, f"{type(exc).__name__} ({getattr(exc.orig, 'sqlstate', '-')})"
            )

    def _transient(self, ev: RawEvent, reason: str) -> Outcome:
        try:
            attempts = self._repo.record_failure(ev.id, reason, self._clock.now(), self._max)
        except DBAPIError:
            attempts = 0  # the database is down: nothing to record, delivery will retry
        if attempts >= self._max:
            log.error(
                "raw event dead-lettered", extra={"raw_event_id": str(ev.id), "reason": reason}
            )
            return Outcome("DEAD", "RETRIES_EXHAUSTED", ev.id)
        raise TransientError(reason)

    def _reject(self, ev: RawEvent, code: str) -> Outcome:
        self._repo.record_outcome(ev.id, "REJECTED", code, None, None, self._clock.now())
        log.info("raw event rejected", extra={"raw_event_id": str(ev.id), "code": code})
        return Outcome("REJECTED", code, ev.id)

    def _process(
        self, ev: RawEvent, claim: EventReceivedData, tenant: uuid.UUID, correlation: Any
    ) -> Outcome:
        if ev.status in ("PROCESSED", "REJECTED"):
            return Outcome("DUPLICATE", None, ev.id)
        # the envelope is only a pointer: it must agree with the trusted record, which alone decides
        # identity
        if (tenant, claim.user_id, claim.habit_id, claim.connection_id) != (
            ev.tenant_id, ev.user_id, ev.habit_id, ev.connection_id,
        ):  # fmt: skip
            return self._reject(ev, "ENVELOPE_MISMATCH")
        if ev.connection_status != "ACTIVE":
            return self._reject(ev, "CONNECTION_REVOKED")
        try:
            event = PartnerEvent.model_validate(ev.payload)
        except ValidationError as exc:
            return self._reject(ev, _payload_code(exc))
        if event.event_id != ev.external_event_id:
            return self._reject(ev, "SCHEMA_INVALID")
        if event.occurred_at.tzinfo is None:
            return self._reject(ev, "TIME_INVALID")
        if event.occurred_at > ev.ingested_at + FUTURE_TOLERANCE:
            return self._reject(ev, "TIME_IN_FUTURE")
        if ev.habit_unit is None or event.unit.strip().lower() != ev.habit_unit.strip().lower():
            return self._reject(ev, "UNIT_MISMATCH")
        try:
            result = self._repo.apply_activity_log(
                ev, event, correlation if isinstance(correlation, str) else ev.correlation_id
            )
        except DBAPIError as exc:
            state = getattr(exc.orig, "sqlstate", None)
            if state in ACTIVITY_REFUSALS:  # a rule of the Activity domain refused it: permanent
                return self._reject(ev, ACTIVITY_REFUSALS[state])
            raise
        if self._after_activity is not None:
            self._after_activity()
        code = (
            "DUPLICATE_LOG" if result.duplicate
            else {"COMPLETED": "COMPLETED", "CORRECTED": "CORRECTED"}.get(
                result.transition, "ALREADY_DONE" if result.status == "DONE" else "PARTIAL"
            )
        )  # fmt: skip
        self._repo.record_outcome(
            ev.id, "PROCESSED", code, result.log_id, result.status, self._clock.now()
        )
        return Outcome("PROCESSED", code, ev.id, result.status)
