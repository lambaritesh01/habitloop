"""Activity outbox relay (ADR-006): committed Activity outbox rows -> a Transport, at least once.

The mechanics (claim, deliver, acknowledge in ONE transaction; backoff; dead after N attempts;
delivery watermark) live in :class:`habitloop_common.outbox_relay.OutboxRelay`; this module binds
them to the ``activity`` schema and the local Challenge inbox. ``published_at`` +
``transport='local-inbox'`` mean "handed to the LOCAL transport" and never an AWS publication.

Run locally:  python -m hl_activity.relay --once        (or: --loop 2)
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime

from habitloop_common.clock import Clock, SystemClock
from habitloop_common.database import Database
from habitloop_common.eventbus import PostgresInboxTransport, Transport
from habitloop_common.outbox_relay import OutboxRelay, RelayResult, RelayStatus, to_envelope
from habitloop_common.sqs import FanOutTransport, SqsTransport, build_sqs_client

from .settings import ActivitySettings

log = logging.getLogger("habitloop.activity.relay")
__all__ = ["Relay", "RelayResult", "RelayStatus", "main", "to_envelope"]


class Relay(OutboxRelay):
    """Relay of the ``activity`` schema."""

    def __init__(
        self,
        db: Database,
        transport: Transport,
        clock: Clock,
        *,
        batch: int = 20,
        max_attempts: int = 5,
        before_ack: Callable[[int], None] | None = None,
        on_watermark: Callable[[datetime], None] | None = None,
    ) -> None:
        super().__init__(
            db,
            "activity",
            transport,
            clock,
            batch=batch,
            max_attempts=max_attempts,
            before_ack=before_ack,
            on_watermark=on_watermark,
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Relay committed Activity outbox events to the local inbox"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=float, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = ActivitySettings()
    enforce_local_aws_guard()
    configure_logging("activity-relay", settings.env, settings.log_level)
    url = os.environ.get("HL_RELAY_DB_URL")
    if not url:
        log.error("HL_RELAY_DB_URL is not set")
        return 2
    clock = SystemClock()
    db = Database(url, "activity.habits")
    inbox = PostgresInboxTransport(db, "challenge.enqueue_event", clock)
    transport: Transport = inbox
    queue = os.environ.get("HL_ANALYTICS_QUEUE_URL")
    if (
        queue
    ):  # fan out to the analytics queue as well (local emulator); both consumers are idempotent
        transport = FanOutTransport([inbox, SqsTransport(build_sqs_client(), queue)])
    relay = Relay(
        db, transport, clock, on_watermark=lambda w: inbox.record_watermark("activity", w)
    )
    try:
        while True:
            result = relay.run_once()
            if result.delivered or result.failed:
                log.info(
                    "relay run",
                    extra={
                        "delivered": result.delivered,
                        "failed": result.failed,
                        "dead": result.dead,
                    },
                )
            if args.once:
                return 0
            time.sleep(args.loop)
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
