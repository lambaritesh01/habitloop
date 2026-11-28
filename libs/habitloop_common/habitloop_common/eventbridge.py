"""EventBridge production transport adapter (application code only; never run against real AWS).

Implements :class:`habitloop_common.eventbus.Transport`. ``deliver`` returns normally ONLY when
EventBridge reported the entry as ingested (``FailedEntryCount == 0`` and an ``EventId`` for the
entry); any other outcome raises :class:`DeliveryError`, so the relay does not acknowledge the
outbox row and retries later.

Contract (from the official PutEvents API reference, read 2026-11-27):
* up to 10 entries per call and a total entry size below 1 MiB; the response ``Entries`` array is
  index-aligned with the request and each failed entry carries ``ErrorCode`` / ``ErrorMessage``;
  ``FailedEntryCount`` counts them;
* a call can succeed (HTTP 200) while individual entries failed - that is why the entry result is
  checked.

Mapping: ``Source`` = ``habitloop.<service>``; ``DetailType`` = the application event type;
``Detail`` = the whole HabitLoop envelope as JSON (so the application ``event_id`` and
``correlation_id`` are preserved independently of the transport-generated EventBridge id, which is
only returned as the delivery status); ``Time`` = ``occurred_at``.

This adapter covers PUBLICATION (relay -> bus) failures only. Failures of EventBridge -> target
delivery are the rule target's retry policy and dead-letter queue; failures inside the Lambda are
the Lambda/SQS error handling (see ``docs/INTEGRATION_SERVICE.md``). None of the three mechanisms
covers the others.

Local-versus-cloud boundary: :func:`build_eventbridge_transport` refuses to build unless
``HL_ENV=aws`` AND ``HL_ALLOW_AWS_PUBLISH=1`` are both set, and the repository's start-up guard
still refuses ``HL_ENV=aws``. With ``HL_ENV=local|test`` only a loopback emulator endpoint is
accepted. Nothing in this module reads credentials or creates resources.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from .eventbus import DeliveryError
from .guard import LocalSafetyError, _host

MAX_ENTRY_BYTES = 1_000_000  # the API reference states "less than 1MB"; kept slightly under
_LOOPBACK = {"127.0.0.1", "localhost", "::1", "moto"}


class EventsClient(Protocol):
    def put_events(self, *, Entries: list[dict[str, Any]]) -> dict[str, Any]: ...


class EventBridgeTransport:
    name = "eventbridge"

    def __init__(self, client: EventsClient, bus_name: str, service: str) -> None:
        if not bus_name or not service.isidentifier():
            raise ValueError("bus_name and a simple service name are required")
        self._client = client
        self._bus = bus_name
        self._source = f"habitloop.{service}"

    def entry(self, envelope: dict[str, Any]) -> dict[str, Any]:
        detail = json.dumps(envelope, separators=(",", ":"), sort_keys=True)
        if len(detail.encode("utf-8")) > MAX_ENTRY_BYTES:
            raise DeliveryError("event too large for EventBridge")
        occurred = datetime.fromisoformat(str(envelope["occurred_at"]))
        return {
            "Source": self._source,
            "DetailType": str(envelope["type"]),
            "Detail": detail,
            "EventBusName": self._bus,
            "Time": occurred,
        }

    def deliver(self, envelope: dict[str, Any]) -> str:
        entry = self.entry(envelope)
        try:
            response = self._client.put_events(Entries=[entry])
        except (ClientError, BotoCoreError) as exc:
            # network / throttling / 5xx / credentials: nothing was published, the outbox row stays
            raise DeliveryError(f"PutEvents call failed ({type(exc).__name__})") from exc
        entries = response.get("Entries") or []
        if len(entries) != 1:
            raise DeliveryError("PutEvents returned an unexpected number of entries")
        result = entries[0]
        if (
            response.get("FailedEntryCount", 0)
            or result.get("ErrorCode")
            or not result.get("EventId")
        ):
            # the error CODE is safe to keep; the message may echo input and is dropped
            raise DeliveryError(
                f"PutEvents entry failed ({result.get('ErrorCode') or 'NoEventId'})"
            )
        return str(result["EventId"])


def build_eventbridge_transport(
    env: Mapping[str, str] | None = None, *, client: EventsClient | None = None, service: str
) -> EventBridgeTransport:
    """Fail-closed factory: no local script calls it; a cloud phase would do so deliberately."""
    env = os.environ if env is None else env
    mode = env.get("HL_ENV", "local")
    bus = env.get("HL_EVENT_BUS_NAME", "")
    if not bus:
        raise LocalSafetyError("HL_EVENT_BUS_NAME is required")
    if mode in ("local", "test"):
        endpoint = env.get("AWS_ENDPOINT_URL_EVENTS") or env.get("AWS_ENDPOINT_URL", "")
        if client is None and (not endpoint or _host(endpoint) not in _LOOPBACK):
            raise LocalSafetyError("local mode needs a loopback emulator endpoint for EventBridge")
    elif mode == "aws":
        if env.get("HL_ALLOW_AWS_PUBLISH") != "1":
            raise LocalSafetyError(
                "publishing to AWS needs HL_ALLOW_AWS_PUBLISH=1 (not authorized yet)"
            )
    else:
        raise LocalSafetyError(f"unknown HL_ENV {mode!r}")
    if client is None:
        import boto3  # imported lazily: local runs never construct a real client

        client = boto3.client("events", endpoint_url=env.get("AWS_ENDPOINT_URL_EVENTS") or None)
    return EventBridgeTransport(client, bus, service)
