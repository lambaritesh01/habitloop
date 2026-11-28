"""SQS transport (producer side): the LOCAL stand-in for the analytics queue; AWS-compatible code.

Implements :class:`habitloop_common.eventbus.Transport`: ``deliver`` returns only after SQS accepted
the message (it returns a ``MessageId``); any SDK error raises :class:`DeliveryError` so the relay
keeps the outbox row deliverable. The message body is the whole HabitLoop envelope, so the
application ``event_id`` survives independently of the SQS message id. Standard queues deliver at
least once and unordered, which is exactly what the consumers are written for.

Nothing here is validated against real SQS (visibility timeouts, redrive and DLQ semantics are only
exercised against an in-process emulator). The factory fails closed: outside ``HL_ENV=aws`` only a
loopback endpoint is accepted.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from .eventbus import DeliveryError, Transport
from .guard import LocalSafetyError, _host

MAX_BODY_BYTES = 250_000  # SQS allows 256 KiB per message; stay under
_LOOPBACK = {"127.0.0.1", "localhost", "::1", "moto"}


class SqsClient(Protocol):
    def send_message(self, **kwargs: Any) -> dict[str, Any]: ...


class SqsTransport:
    name = "local-sqs"

    def __init__(self, client: SqsClient, queue_url: str) -> None:
        if not queue_url:
            raise ValueError("queue_url is required")
        self._client = client
        self._queue_url = queue_url

    def deliver(self, envelope: dict[str, Any]) -> str:
        body = json.dumps(envelope, separators=(",", ":"), sort_keys=True)
        if len(body.encode("utf-8")) > MAX_BODY_BYTES:
            raise DeliveryError("event too large for SQS")
        try:
            response = self._client.send_message(
                QueueUrl=self._queue_url,
                MessageBody=body,
                MessageAttributes={
                    "event_type": {"DataType": "String", "StringValue": str(envelope["type"])}
                },
            )
        except (ClientError, BotoCoreError) as exc:
            raise DeliveryError(f"SendMessage failed ({type(exc).__name__})") from exc
        message_id = response.get("MessageId")
        if not message_id:
            raise DeliveryError("SendMessage returned no MessageId")
        return str(message_id)


class FanOutTransport:
    """Deliver one envelope to several consumers.

    All must accept it, otherwise nothing is acknowledged and the whole event is delivered again;
    every consumer is idempotent, so repeating the ones that already accepted it is safe.
    """

    name = "local-fanout"

    def __init__(self, transports: list[Transport]) -> None:
        if not transports:
            raise ValueError("at least one transport is required")
        self._transports = transports

    def deliver(self, envelope: dict[str, Any]) -> str:
        return ",".join(t.deliver(envelope) for t in self._transports)[:200]


def build_sqs_client(env: Mapping[str, str] | None = None) -> Any:
    """A boto3 SQS client for the explicit local endpoint ``HL_SQS_ENDPOINT`` (fail closed)."""
    env = os.environ if env is None else env
    endpoint = env.get("HL_SQS_ENDPOINT", "")
    mode = env.get("HL_ENV", "local")
    if mode == "aws":
        # cloud mode (explicit opt-in, no emulator endpoint): a real SQS client (task role)
        if env.get("HL_ALLOW_AWS_RUNTIME") != "1" or endpoint:
            raise LocalSafetyError(
                "cloud mode needs HL_ALLOW_AWS_RUNTIME=1 and no emulator endpoint"
            )
        import boto3

        return boto3.client("sqs", region_name=env.get("AWS_REGION", "us-east-1"))
    if not endpoint or _host(endpoint) not in _LOOPBACK:
        raise LocalSafetyError("HL_SQS_ENDPOINT must point at a loopback emulator")
    import boto3
    from botocore.config import Config

    return boto3.client(
        "sqs",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",  # noqa: S106 - dummy emulator credential
        config=Config(connect_timeout=3, read_timeout=25, retries={"max_attempts": 1}),
    )
