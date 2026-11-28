"""Challenge event worker: applies Activity lifecycle events from the local inbox to the ledger.

Trusted internal boundary: the worker has its own database role (``svc_challenge_worker``). It can
only claim rows that the relay role wrote to the inbox and apply them through
``challenge.apply_activity_event``; there is no HTTP endpoint that accepts progress. Each event is
claimed, applied and marked done in ONE transaction:

* success -> commit (ledger, derived progress, processed-event record and inbox status move
  together);
* transient failure -> rollback, then the attempt is recorded with backoff (``fail_event``; dead
  after N);
* permanent contract violation (bad schema, event id reused with another payload, two states
  claiming one version) -> rollback, then dead-letter with a reason, visible through ``status()``;
* process crash -> the open transaction is rolled back by the database; the row is claimed again
  later.

Delivery is at least once and unordered, so correctness lives in the ledger rules (see migration
0002).

Run locally:  python -m hl_challenge.worker --once        (or: --loop 2)
"""

from __future__ import annotations

import argparse
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from habitloop_common.clock import Clock, SystemClock
from habitloop_common.database import Database
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .settings import ChallengeSettings

log = logging.getLogger("habitloop.challenge.worker")
PERMANENT = {"HL330", "HL331", "HL332", "HL333", "HL334"}


class OccurrenceState(BaseModel):
    """The consumer's view of the Activity occurrence contract (activity.occurrence.*.v1)."""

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
    cause: str


class Envelope(BaseModel):
    event_id: uuid.UUID
    type: Literal[
        "activity.occurrence.completed",
        "activity.occurrence.missed",
        "activity.occurrence.corrected",
    ]
    version: Literal[1]
    tenant_id: uuid.UUID
    correlation_id: str | None = None
    occurred_at: datetime
    data: OccurrenceState


@dataclass(frozen=True)
class WorkerResult:
    applied: int
    no_change: int
    duplicates: int
    retried: int
    dead: int
    finalized: int


@dataclass(frozen=True)
class WorkerStatus:
    pending: int
    dead: int
    done: int


class Crash(BaseException):
    """Raised by tests inside the before_commit hook to prove interruption safety."""


class Worker:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        *,
        max_attempts: int = 5,
        before_commit: Callable[[int], None] | None = None,
    ) -> None:
        self._db = db
        self._clock = clock
        self._max = max_attempts
        self._before_commit = (
            before_commit  # test hook: fail or crash after applying, before commit
        )

    def process_one(self) -> str | None:
        """One claimed event. Returns the outcome, or None when the inbox has nothing due."""
        now = self._clock.now()
        inbox_id: int | None = None
        conn = self._db.engine.connect()
        tx = conn.begin()
        try:
            row = (
                conn.execute(text("SELECT * FROM challenge.claim_event(:now)"), {"now": now})
                .mappings()
                .first()
            )
            if row is None:
                tx.rollback()
                return None
            inbox_id = int(row["out_id"])
            try:
                Envelope.model_validate(row["out_envelope"])
            except ValidationError as exc:
                tx.rollback()
                self._record(
                    inbox_id, "dead", f"contract violation: {exc.error_count()} invalid field(s)"
                )
                return "DEAD"
            outcome = conn.execute(
                text("SELECT out_outcome FROM challenge.apply_activity_event(:id, :now)"),
                {"id": inbox_id, "now": now},
            ).scalar_one()
            if self._before_commit is not None:
                self._before_commit(inbox_id)
            tx.commit()
            return str(outcome)
        except DBAPIError as exc:
            tx.rollback()
            state = getattr(exc.orig, "sqlstate", None) or "-"
            if inbox_id is None:
                raise
            if state in PERMANENT:
                self._record(inbox_id, "dead", f"rejected ({state})")
                return "DEAD"
            self._record(inbox_id, "retry", f"{type(exc).__name__} ({state})")
            return "RETRY"
        except Exception as exc:
            tx.rollback()
            if inbox_id is None:
                raise
            self._record(inbox_id, "retry", type(exc).__name__)
            return "RETRY"
        finally:  # a BaseException (a crash) leaves the rollback to the database
            conn.close()

    def _record(self, inbox_id: int, kind: Literal["retry", "dead"], reason: str) -> None:
        with self._db.system() as conn:
            if kind == "dead":
                conn.execute(
                    text("SELECT challenge.dead_letter_event(:id, :r, :now)"),
                    {"id": inbox_id, "r": reason, "now": self._clock.now()},
                )
                log.error("event dead-lettered", extra={"inbox_id": inbox_id, "reason": reason})
            else:
                conn.execute(
                    text("SELECT challenge.fail_event(:id, :r, :now, :max)"),
                    {"id": inbox_id, "r": reason, "now": self._clock.now(), "max": self._max},
                )
                log.warning("event will be retried", extra={"inbox_id": inbox_id, "reason": reason})

    def finalize(self) -> int:
        with self._db.system() as conn:
            return int(
                conn.execute(
                    text("SELECT challenge.finalize_participations(:now)"),
                    {"now": self._clock.now()},
                ).scalar_one()
            )

    def run_once(self, limit: int = 200) -> WorkerResult:
        counts = {"APPLIED": 0, "NO_CHANGE": 0, "DUPLICATE": 0, "RETRY": 0, "DEAD": 0}
        for _ in range(limit):
            outcome = self.process_one()
            if outcome is None:
                break
            counts[outcome] = counts.get(outcome, 0) + 1
            if outcome == "RETRY":
                break  # back off: the failed row is not due again immediately
        return WorkerResult(
            counts["APPLIED"],
            counts["NO_CHANGE"],
            counts["DUPLICATE"],
            counts["RETRY"],
            counts["DEAD"],
            self.finalize(),
        )

    def status(self) -> WorkerStatus:
        with self._db.system() as conn:
            r = conn.execute(text("SELECT * FROM challenge.worker_status()")).one()
        return WorkerStatus(r[0], r[1], r[2])


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply queued Activity events to Challenge progress"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=float, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = ChallengeSettings()
    enforce_local_aws_guard()
    configure_logging("challenge-worker", settings.env, settings.log_level)
    if not settings.worker_db_url:
        log.error("HL_WORKER_DB_URL is not set")
        return 2
    db = Database(settings.worker_db_url, "challenge.challenges")
    worker = Worker(db, SystemClock(), max_attempts=settings.max_delivery_attempts)
    try:
        while True:
            result = worker.run_once()
            if any(
                (
                    result.applied,
                    result.no_change,
                    result.duplicates,
                    result.retried,
                    result.dead,
                    result.finalized,
                )
            ):
                log.info(
                    "worker run",
                    extra={
                        "applied": result.applied,
                        "no_change": result.no_change,
                        "duplicates": result.duplicates,
                        "retried": result.retried,
                        "dead": result.dead,
                        "finalized": result.finalized,
                    },
                )
            if args.once:
                return 0
            time.sleep(args.loop)
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
