"""Trusted queue consumer: SQS (local emulator) -> :class:`Projector`; no HTTP ingestion.

Message lifecycle (standard-queue semantics, at least once):
* the message is deleted only AFTER the projector finished every projection write and the processing
  record is ``DONE``;
* any exception (DynamoDB unavailable, lost compare-and-set, injected fault, process death) leaves
  the message in the queue; it becomes
  visible again after the visibility timeout and is processed again - the projector is idempotent,
  so that is safe;
* a permanent problem (invalid schema, conflicting payload, event that needs a rebuild) is copied to
  the dead-letter queue and deleted, so a
  poison message cannot block the queue; a message received ``max_receive_count`` times is treated
  the same way.
Local delivery against an emulator proves the application logic only, not SQS visibility, redrive or
IAM behaviour.

Run locally:  python -m hl_analytics.consumer --once        (or: --loop 2)
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from habitloop_common.clock import SystemClock
from habitloop_common.metrics import EmfMetrics, Metrics

from .aws import dynamodb_client, sqs_client
from .projector import Projector
from .settings import AnalyticsSettings
from .store import Store

log = logging.getLogger("habitloop.analytics.consumer")


@dataclass
class ConsumeResult:
    processed: int = 0
    retried: int = 0
    dead: int = 0

    def __add__(self, other: ConsumeResult) -> ConsumeResult:
        return ConsumeResult(
            self.processed + other.processed, self.retried + other.retried, self.dead + other.dead
        )


def unwrap(body: dict[str, Any]) -> dict[str, Any]:
    """Accept the bare envelope or an EventBridge-shaped event whose ``detail`` is the envelope."""
    detail = body.get("detail")
    return dict(detail) if "detail-type" in body and isinstance(detail, dict) else body


class Consumer:
    def __init__(
        self,
        sqs: Any,
        queue_url: str,
        projector: Projector,
        metrics: Metrics,
        *,
        dlq_url: str | None = None,
        max_receive_count: int = 5,
        visibility_timeout: int = 0,
    ) -> None:
        self._sqs = sqs
        self._queue = queue_url
        self._projector = projector
        self._metrics = metrics
        self._dlq = dlq_url
        self._max = max_receive_count
        self._visibility = visibility_timeout

    def run_once(self, max_messages: int = 10, wait_seconds: int = 0) -> ConsumeResult:
        result = ConsumeResult()
        response = self._sqs.receive_message(
            QueueUrl=self._queue,
            MaxNumberOfMessages=max_messages,
            WaitTimeSeconds=wait_seconds,
            VisibilityTimeout=self._visibility,
            AttributeNames=["ApproximateReceiveCount"],
        )
        for message in response.get("Messages", []):
            result += self._handle(message)
        return result

    def drain(self, max_rounds: int = 50) -> ConsumeResult:
        total = ConsumeResult()
        for _ in range(max_rounds):
            r = self.run_once()
            total += r
            if r.processed == 0 and r.dead == 0 and r.retried == 0:
                break
        return total

    def _handle(self, message: dict[str, Any]) -> ConsumeResult:
        receipt = message["ReceiptHandle"]
        receives = int(message.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
        try:
            envelope = unwrap(json.loads(message["Body"]))
        except (ValueError, TypeError, KeyError):
            return self._park(message, "unparseable")
        try:
            outcome = self._projector.apply(envelope)
        except Exception as exc:  # transient by definition: nothing was acknowledged
            self._metrics.emit("ProjectionFailure", Error=type(exc).__name__)
            log.warning(
                "projection failed; message stays queued",
                extra={"error_type": type(exc).__name__, "receives": receives},
            )
            if receives >= self._max:
                return self._park(message, f"max receives ({type(exc).__name__})")
            return ConsumeResult(retried=1)
        if outcome.kind in ("INVALID", "CONFLICT"):
            return self._park(message, outcome.kind.lower())
        self._sqs.delete_message(QueueUrl=self._queue, ReceiptHandle=receipt)
        return ConsumeResult(processed=1)

    def _park(self, message: dict[str, Any], reason: str) -> ConsumeResult:
        if self._dlq:
            self._sqs.send_message(
                QueueUrl=self._dlq,
                MessageBody=message["Body"],
                MessageAttributes={"reason": {"DataType": "String", "StringValue": reason[:100]}},
            )
        self._sqs.delete_message(QueueUrl=self._queue, ReceiptHandle=message["ReceiptHandle"])
        self._metrics.emit("EventDeadLettered", Reason=reason.split(" ")[0])
        log.error("event moved to the dead-letter queue", extra={"reason": reason})
        return ConsumeResult(dead=1)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Apply queued Activity/Challenge events to the analytics projection"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", type=float, metavar="SECONDS")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard
    from habitloop_common.logging import configure_logging

    settings = AnalyticsSettings()
    enforce_local_aws_guard()
    configure_logging("analytics-consumer", settings.env, settings.log_level)
    from habitloop_common.guard import cloud_mode

    cloud = cloud_mode()
    if not settings.analytics_queue_url or (
        not cloud and not (settings.dynamodb_endpoint and settings.sqs_endpoint)
    ):
        log.error("HL_DYNAMODB_ENDPOINT, HL_SQS_ENDPOINT and HL_ANALYTICS_QUEUE_URL are required")
        return 2
    clock, metrics = SystemClock(), EmfMetrics("analytics")
    store = Store(dynamodb_client(settings.dynamodb_endpoint), settings.dynamodb_table)
    consumer = Consumer(
        sqs_client(settings.sqs_endpoint),
        settings.analytics_queue_url,
        Projector(store, clock, metrics),
        metrics,
        dlq_url=settings.analytics_dlq_url,
        max_receive_count=settings.max_receive_count,
        # Real SQS counts every receive and redrives after maxReceiveCount: a failed projection (for example an
        # event that arrives before the habit it belongs to) must wait before the next attempt. The local emulator
        # does not enforce redrive, which is why visibility 0 went unnoticed until the first cloud run.
        visibility_timeout=30 if cloud else 0,
    )
    while True:
        result = consumer.drain() if args.once else consumer.run_once(wait_seconds=1)
        if result.processed or result.retried or result.dead:
            log.info(
                "consumer run",
                extra={
                    "processed": result.processed,
                    "retried": result.retried,
                    "dead": result.dead,
                },
            )
        if args.once:
            return 0
        time.sleep(args.loop)


if __name__ == "__main__":
    raise SystemExit(main())
