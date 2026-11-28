"""AWS Lambda entry point: validate, enrich and normalise ``integration.event.received`` events.

``handler(event, context)`` is the function a deployed Lambda would register
(``hl_integration.lambda_handler.handler``). It is executed LOCALLY by the relay's
``LocalLambdaTransport`` and by the tests with the SAME code path; nothing here has run in AWS. The
database identity is the narrow worker role (``HL_INTEGRATION_WORKER_DB_URL`` locally; RDS IAM
authentication inside a VPC in the cloud - cloud-gated, not exercised here). The handler never
receives, needs or forwards a user JWT.

Accepted input shapes
* an EventBridge event (``detail-type`` / ``detail`` = the HabitLoop envelope) - the rule target
  shape;
* an SQS batch (``Records[].body`` = JSON of an EventBridge event) - the shape when a queue sits
  between EventBridge and the function. The response then carries ``batchItemFailures``
  (``itemIdentifier`` = ``messageId``) for TRANSIENT failures only, which is what
  ``ReportBatchItemFailures`` on the event source mapping expects;
* a bare envelope (local convenience).

Failure semantics (three different mechanisms, none covers the others):
* publication failure (relay -> EventBridge) is handled by the relay/outbox, not here;
* target delivery failure (EventBridge -> Lambda) is the rule target's retry policy + DLQ, not here;
* Lambda execution failure: a transient problem raises ``TransientError`` (direct/async invocation)
  or is reported in ``batchItemFailures`` (SQS). Permanent outcomes (business-invalid, rejected,
  duplicate, invalid envelope) RETURN normally because retrying cannot change them; the evidence is
  the ``raw_events`` row.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

from habitloop_common.clock import Clock, SystemClock
from habitloop_common.database import Database

from .normalizer import Outcome, Processor, TransientError, WorkerRepository
from .settings import IntegrationSettings

log = logging.getLogger("habitloop.integration.lambda")
Handler = Callable[[dict[str, Any], Any], dict[str, Any]]


def _outcome_dict(outcome: Outcome) -> dict[str, Any]:
    return {
        "outcome": outcome.kind,
        "code": outcome.code,
        "raw_event_id": str(outcome.raw_event_id) if outcome.raw_event_id else None,
        "activity_status": outcome.activity_status,
    }


def _envelope_of(event: dict[str, Any]) -> dict[str, Any]:
    if "detail-type" in event and isinstance(event.get("detail"), dict):
        return dict(event["detail"])
    return event


def make_handler(processor: Processor) -> Handler:
    def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
        records = event.get("Records")
        if isinstance(records, list) and records and records[0].get("eventSource") == "aws:sqs":
            failures: list[dict[str, str]] = []
            results: list[dict[str, Any]] = []
            for record in records:
                try:
                    body = json.loads(record["body"])
                    results.append(_outcome_dict(processor.process(_envelope_of(body))))
                except TransientError:
                    failures.append({"itemIdentifier": str(record.get("messageId", ""))})
                except (KeyError, ValueError, TypeError):
                    # malformed message: permanent, retrying cannot fix it; the queue's DLQ policy
                    # is not triggered
                    results.append({"outcome": "INVALID_ENVELOPE", "code": "MALFORMED_MESSAGE"})
            return {"batchItemFailures": failures, "results": results}
        return _outcome_dict(processor.process(_envelope_of(event)))  # TransientError propagates

    return handler


_default: Handler | None = None


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """The deployed entry point; builds its dependencies once per execution environment."""
    global _default
    if _default is None:
        _default = make_handler(build_processor())
    return _default(event, context)


def build_processor(clock: Clock | None = None, db: Database | None = None) -> Processor:
    settings = IntegrationSettings()
    if db is None:
        url = settings.integration_worker_db_url
        if not url:
            raise RuntimeError("HL_INTEGRATION_WORKER_DB_URL is not set")
        db = Database(url, "integration.raw_events")
    return Processor(
        WorkerRepository(db), clock or SystemClock(), max_attempts=settings.max_processing_attempts
    )
