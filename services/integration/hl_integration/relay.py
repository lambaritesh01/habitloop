"""Integration outbox relay: committed ``integration.event.received`` rows -> a Transport.

Locally the transport is :class:`LocalLambdaTransport`, which invokes the real Lambda handler in
process (the stand-in for EventBridge -> Lambda) and records ``transport = 'local-lambda'``. The
EventBridge adapter implements the same ``Transport`` protocol (``habitloop_common.eventbridge``)
and is NOT wired here: that is a cloud-gated step.

Run locally:  python -m hl_integration.relay --once        (or: --loop 2)
Environment: ``HL_RELAY_DB_URL`` (svc_relay) and ``HL_INTEGRATION_WORKER_DB_URL``
(svc_integration_worker, used by the handler).
"""

from __future__ import annotations

import argparse
import logging
import os
import time
import uuid
from typing import Any

from habitloop_common.clock import Clock, SystemClock
from habitloop_common.database import Database
from habitloop_common.eventbus import DeliveryError
from habitloop_common.outbox_relay import OutboxRelay

from .lambda_handler import Handler, build_processor, make_handler
from .normalizer import TransientError
from .settings import IntegrationSettings

log = logging.getLogger("habitloop.integration.relay")


class LocalLambdaTransport:
    """LOCAL stand-in for EventBridge -> Lambda: calls the real handler in process."""

    name = "local-lambda"

    def __init__(self, handler: Handler, clock: Clock) -> None:
        self._handler = handler
        self._clock = clock

    def deliver(self, envelope: dict[str, Any]) -> str:
        event = {
            "version": "0",
            "id": str(
                uuid.uuid4()
            ),  # a transport-generated id, independent of the application event id
            "detail-type": envelope["type"],
            "source": "habitloop.integration",
            "time": self._clock.now().isoformat(),
            "detail": envelope,
        }
        try:
            result = self._handler(event, None)
        except TransientError as exc:
            raise DeliveryError(f"handler asked for a retry ({exc})") from exc
        except (
            Exception
        ) as exc:  # execution failure inside the handler: the delivery is not acknowledged
            raise DeliveryError(f"handler failed ({type(exc).__name__})") from exc
        return str(result.get("outcome", "OK"))


def build_relay(
    relay_db: Database,
    handler: Handler,
    clock: Clock,
    *,
    before_ack: Any = None,
    max_attempts: int = 5,
    transport: Any = None,
) -> OutboxRelay:
    return OutboxRelay(
        relay_db,
        "integration",
        transport or LocalLambdaTransport(handler, clock),
        clock,
        before_ack=before_ack,
        max_attempts=max_attempts,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Relay Integration outbox events to the local Lambda handler"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=float, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = IntegrationSettings()
    enforce_local_aws_guard()
    configure_logging("integration-relay", settings.env, settings.log_level)
    url = os.environ.get("HL_RELAY_DB_URL")
    if not url or not settings.integration_worker_db_url:
        log.error("HL_RELAY_DB_URL and HL_INTEGRATION_WORKER_DB_URL are required")
        return 2
    clock = SystemClock()
    relay_db = Database(url, "integration.raw_events")
    handler = make_handler(build_processor(clock))
    transport = None
    from habitloop_common.guard import cloud_mode

    if cloud_mode():  # deployed: publish to EventBridge; a rule invokes the real Lambda
        from habitloop_common.eventbridge import build_eventbridge_transport

        transport = build_eventbridge_transport(service="integration")
    relay = build_relay(relay_db, handler, clock, transport=transport)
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
        relay_db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
