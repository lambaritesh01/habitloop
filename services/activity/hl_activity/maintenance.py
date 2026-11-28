"""Occurrence generation and closure: the local stand-in for the scheduled job.

``run_once`` is idempotent and takes an injectable clock. Eventually an EventBridge schedule rule
(every 15 minutes) will invoke the same logic from a Lambda that reaches PostgreSQL through IAM
database authentication (ADR-007). Nothing here provisions or calls AWS.

Run locally:  python -m hl_activity.maintenance --once        (or: --loop 60)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo

from habitloop_common.clock import Clock, SystemClock
from habitloop_common.database import Database
from sqlalchemy import text

from . import schedule as sched
from .settings import ActivitySettings

log = logging.getLogger("habitloop.activity.maintenance")


@dataclass(frozen=True)
class MaintenanceResult:
    occurrences_created: int
    occurrences_closed: int


def materialize_all(db: Database, clock: Clock) -> int:
    """Create missing occurrences for every live schedule version up to the horizon (idempotent)."""
    now = clock.now()
    with db.system() as conn:
        targets = conn.execute(
            text("SELECT * FROM activity.list_materialization_targets(:now)"), {"now": now}
        ).all()
    created = 0
    for t in targets:
        tz = ZoneInfo(t.out_timezone)
        schedule = sched.Schedule(
            t.out_frequency,
            tuple(t.out_weekdays),
            t.out_window_start,
            t.out_window_end,
            t.out_timezone,
        )
        first = (
            (t.out_last_local_date + timedelta(days=1))
            if t.out_last_local_date
            else t.out_effective_from
        )
        rows = sched.occurrence_rows(
            schedule,
            effective_from=t.out_effective_from,
            next_effective_utc=t.out_next_effective_utc,
            from_date=first,
            to_date=sched.local_today(now, tz) + timedelta(days=sched.HORIZON_DAYS - 1),
        )
        if not rows:
            continue
        with db.system() as conn:
            created += conn.execute(
                text("SELECT activity.materialize_occurrences(:v, CAST(:rows AS jsonb))"),
                {"v": t.out_version_id, "rows": json.dumps(rows)},
            ).scalar_one()
    return created


def close_overdue(db: Database, clock: Clock, correlation_id: str = "maintenance") -> int:
    """OPEN -> MISSED once the local day has ended. DONE and MISSED rows are never touched."""
    with db.system() as conn:
        return int(
            conn.execute(
                text("SELECT activity.close_overdue(:now, :corr)"),
                {"now": clock.now(), "corr": correlation_id},
            ).scalar_one()
        )


def run_once(db: Database, clock: Clock, correlation_id: str = "maintenance") -> MaintenanceResult:
    return MaintenanceResult(
        occurrences_created=materialize_all(db, clock),
        occurrences_closed=close_overdue(db, clock, correlation_id),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate occurrences and close overdue ones")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=int, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = ActivitySettings()
    enforce_local_aws_guard()
    configure_logging("activity-maintenance", settings.env, settings.log_level)
    # the maintenance functions are cross-tenant: they are executable only by the dedicated
    # scheduler role
    url = os.environ.get("HL_SCHEDULER_DB_URL")
    if not url:
        log.error("HL_SCHEDULER_DB_URL is not set")
        return 2
    db = Database(url, "activity.habits")
    clock = SystemClock()
    try:
        while True:
            result = run_once(db, clock)
            log.info(
                "maintenance run",
                extra={
                    "occurrences_created": result.occurrences_created,
                    "occurrences_closed": result.occurrences_closed,
                },
            )
            if args.once:
                return 0
            time.sleep(args.loop)
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
