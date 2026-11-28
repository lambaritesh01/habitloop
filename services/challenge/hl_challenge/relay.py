"""Challenge outbox relay: committed lifecycle events -> a Transport (a local file by default).

Same mechanics as the Activity relay (:class:`habitloop_common.outbox_relay.OutboxRelay`). The
default LOCAL transport appends JSON lines to ``HL_CHALLENGE_EVENTS_FILE`` (a stand-in for the
Analytics consumer of Phase 3E); the EventBridge adapter implements the same ``Transport`` protocol
and is not wired here (cloud- gated).

Run locally:  python -m hl_challenge.relay --once        (or: --loop 2)
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path

from habitloop_common.clock import SystemClock
from habitloop_common.database import Database
from habitloop_common.eventbus import FileTransport, Transport
from habitloop_common.outbox_relay import OutboxRelay
from habitloop_common.sqs import FanOutTransport, SqsTransport, build_sqs_client

from .settings import ChallengeSettings

log = logging.getLogger("habitloop.challenge.relay")


def main() -> int:
    parser = argparse.ArgumentParser(description="Relay Challenge lifecycle events to a local sink")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=float, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = ChallengeSettings()
    enforce_local_aws_guard()
    configure_logging("challenge-relay", settings.env, settings.log_level)
    url = os.environ.get("HL_RELAY_DB_URL")
    sink = os.environ.get("HL_CHALLENGE_EVENTS_FILE")
    if not url or not sink:
        log.error("HL_RELAY_DB_URL and HL_CHALLENGE_EVENTS_FILE are required")
        return 2
    clock = SystemClock()
    db = Database(url, "challenge.challenges")
    transport: Transport = FileTransport(Path(sink))
    queue = os.environ.get("HL_ANALYTICS_QUEUE_URL")
    if queue:  # the analytics queue is a second consumer of the same lifecycle events
        transport = FanOutTransport([transport, SqsTransport(build_sqs_client(), queue)])
    relay = OutboxRelay(db, "challenge", transport, clock)
    try:
        while True:
            result = relay.run_once()
            if result.delivered or result.failed:
                log.info(
                    "relay run", extra={"delivered": result.delivered, "failed": result.failed}
                )
            if args.once:
                return 0
            time.sleep(args.loop)
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
