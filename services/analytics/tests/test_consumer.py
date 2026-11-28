"""The trusted queue consumer and the SQS producer transport: acknowledgement only after projection, retries, dead letters."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from habitloop_common.eventbus import DeliveryError
from habitloop_common.sqs import FanOutTransport, SqsTransport
from hl_analytics.consumer import Consumer
from hl_analytics.projector import Projector
from hl_analytics.store import user_pk
from hl_analytics.testkit import envelope, habit_created, occurrence, schedule_version

pytestmark = pytest.mark.integration


@pytest.fixture
def queues(sqs: Any) -> tuple[str, str]:
    main = sqs.create_queue(
        QueueName="q-" + uuid.uuid4().hex[:10], Attributes={"VisibilityTimeout": "0"}
    )["QueueUrl"]
    dlq = sqs.create_queue(QueueName="dlq-" + uuid.uuid4().hex[:10])["QueueUrl"]
    return main, dlq


def depth(sqs: Any, url: str) -> int:
    attrs = sqs.get_queue_attributes(
        QueueUrl=url,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )["Attributes"]
    return int(attrs["ApproximateNumberOfMessages"]) + int(
        attrs["ApproximateNumberOfMessagesNotVisible"]
    )


def send(sqs: Any, url: str, body: dict[str, Any] | str) -> None:
    sqs.send_message(QueueUrl=url, MessageBody=body if isinstance(body, str) else json.dumps(body))


def consumer(
    sqs: Any, queues: tuple[str, str], projector: Projector, metrics: Any, **kw: Any
) -> Consumer:
    return Consumer(sqs, queues[0], projector, metrics, dlq_url=queues[1], **kw)


def test_messages_are_projected_and_deleted_only_after_success(
    sqs, queues, projector, metrics, store, ids, clock
):
    send(sqs, queues[0], habit_created(ids))
    send(sqs, queues[0], schedule_version(ids))
    send(sqs, queues[0], occurrence(ids, clock.now().date() - timedelta(days=1)))
    result = consumer(sqs, queues, projector, metrics).drain()
    assert (result.processed, result.dead) == (3, 0) and depth(sqs, queues[0]) == 0
    assert store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")["totals"]["done"] == 1


def test_a_failed_projection_keeps_the_message_and_it_is_applied_on_redelivery(
    sqs, queues, store, clock, metrics, ids
):
    state = {"fail": True}

    def flaky(step: str) -> None:
        if state["fail"] and step == "after_summary":
            raise ConnectionError("DynamoDB throttled")

    broken = Projector(store, clock, metrics, after_step=flaky)
    send(sqs, queues[0], occurrence(ids, clock.now().date() - timedelta(days=1)))
    c = consumer(sqs, queues, broken, metrics)
    first = c.run_once()
    assert (first.processed, first.retried) == (0, 1) and depth(
        sqs, queues[0]
    ) == 1  # NOT acknowledged
    assert "ProjectionFailure" in metrics.names()
    state["fail"] = False
    assert c.drain().processed == 1 and depth(sqs, queues[0]) == 0
    assert store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")["totals"]["done"] == 1


def test_a_consumer_restart_resumes_from_the_queue_without_double_counting(
    sqs, queues, store, clock, metrics, ids
):
    day = clock.now().date() - timedelta(days=1)
    e = occurrence(ids, day)
    for _ in range(3):  # at-least-once: the same event delivered three times
        send(sqs, queues[0], e)
    first = consumer(sqs, queues, Projector(store, clock, metrics), metrics)
    first.run_once(max_messages=1)
    second = consumer(
        sqs, queues, Projector(store, clock, metrics), metrics
    )  # a "restarted" process
    second.drain()
    assert depth(sqs, queues[0]) == 0
    assert store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")["totals"]["closed"] == 1


def test_permanent_problems_go_to_the_dead_letter_queue_with_a_reason(
    sqs, queues, projector, metrics, ids, clock
):
    day = clock.now().date() - timedelta(days=1)
    first = occurrence(ids, day, "DONE", event_id=str(uuid.uuid4()))
    conflicting = occurrence(ids, day, "MISSED", version=2, event_id=str(uuid.uuid4()))
    send(sqs, queues[0], first)
    send(sqs, queues[0], conflicting)  # same version, different state
    send(sqs, queues[0], {"not": "an envelope"})
    send(sqs, queues[0], "{definitely not json")
    send(sqs, queues[0], schedule_version(ids, user=False))  # needs a rebuild
    result = consumer(sqs, queues, projector, metrics).drain()
    assert (
        (result.processed, result.dead) == (1, 4)
        and depth(sqs, queues[0]) == 0
        and depth(sqs, queues[1]) == 4
    )
    assert "EventDeadLettered" in metrics.names()
    reasons = set()
    while depth(sqs, queues[1]):
        for m in sqs.receive_message(
            QueueUrl=queues[1], MessageAttributeNames=["All"], MaxNumberOfMessages=10
        ).get("Messages", []):
            reasons.add(m["MessageAttributes"]["reason"]["StringValue"])
            sqs.delete_message(QueueUrl=queues[1], ReceiptHandle=m["ReceiptHandle"])
    assert reasons == {"conflict", "invalid", "unparseable"}


def test_a_message_that_keeps_failing_is_parked_after_the_maximum_number_of_receives(
    sqs, queues, store, clock, metrics, ids
):
    def always(step: str) -> None:
        raise RuntimeError("poison")

    send(sqs, queues[0], occurrence(ids, clock.now().date() - timedelta(days=1)))
    c = consumer(
        sqs,
        queues,
        Projector(store, clock, metrics, after_step=always),
        metrics,
        max_receive_count=3,
    )
    results = [c.run_once() for _ in range(3)]
    assert [r.retried for r in results] == [1, 1, 0] and results[-1].dead == 1
    assert depth(sqs, queues[0]) == 0 and depth(sqs, queues[1]) == 1


def test_an_eventbridge_shaped_message_is_unwrapped_to_the_envelope(
    sqs, queues, projector, metrics, ids, clock, store
):
    e = occurrence(ids, clock.now().date() - timedelta(days=1))
    send(
        sqs,
        queues[0],
        {
            "version": "0",
            "id": "aws-id",
            "detail-type": e["type"],
            "source": "habitloop.activity",
            "detail": e,
        },
    )
    assert consumer(sqs, queues, projector, metrics).drain().processed == 1
    assert store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")["totals"]["done"] == 1


def test_unsubscribed_events_are_acknowledged_without_a_projection(
    sqs, queues, projector, metrics, ids, store
):
    send(
        sqs,
        queues[0],
        envelope(
            ids.tenant,
            "activity.habit.updated",
            {"habit_id": ids.habit, "user_id": ids.user, "changed_fields": ["name"]},
        ),
    )
    assert (
        consumer(sqs, queues, projector, metrics).drain().processed == 1
        and store.query(user_pk(ids.tenant, ids.user)) == []
    )


# ---- producer side: the SQS transport and the fan-out --------------------------------------------------------------------------------
def test_the_sqs_transport_sends_the_whole_envelope_and_returns_the_message_id(sqs, queues, ids):
    e = occurrence(ids, __import__("datetime").date(2026, 12, 8))
    status = SqsTransport(sqs, queues[0]).deliver(e)
    assert status
    msg = sqs.receive_message(QueueUrl=queues[0], MessageAttributeNames=["All"])["Messages"][0]
    body = json.loads(msg["Body"])
    assert (
        body["event_id"] == e["event_id"] != status and body["correlation_id"] == "corr-analytics-1"
    )  # application id kept
    assert msg["MessageAttributes"]["event_type"]["StringValue"] == e["type"]


def test_sqs_failures_are_delivery_errors_that_keep_the_outbox_row(sqs, ids):
    bad = SqsTransport(sqs, "http://127.0.0.1:1/000000000000/nope")
    with pytest.raises(DeliveryError):
        bad.deliver(occurrence(ids, __import__("datetime").date(2026, 12, 8)))


def test_fan_out_needs_every_consumer_and_each_consumer_gets_the_event(sqs, queues, ids):
    got: list[str] = []

    class Rec:
        name = "rec"

        def deliver(self, envelope: dict[str, Any]) -> str:
            got.append(envelope["event_id"])
            return "ok"

    class Down:
        name = "down"

        def deliver(self, envelope: dict[str, Any]) -> str:
            raise DeliveryError("down")

    e = occurrence(ids, __import__("datetime").date(2026, 12, 8))
    FanOutTransport([Rec(), SqsTransport(sqs, queues[0])]).deliver(e)
    assert got == [e["event_id"]] and depth(sqs, queues[0]) == 1
    with pytest.raises(DeliveryError):
        FanOutTransport([Rec(), Down()]).deliver(e)
    with pytest.raises(ValueError):
        FanOutTransport([])


def test_the_sqs_client_factory_refuses_non_local_endpoints():
    from habitloop_common.guard import LocalSafetyError
    from habitloop_common.sqs import build_sqs_client

    for env in (
        {},
        {"HL_SQS_ENDPOINT": "https://sqs.eu-west-1.amazonaws.com"},
        {"HL_ENV": "aws", "HL_SQS_ENDPOINT": "http://127.0.0.1:1"},
    ):
        with pytest.raises(LocalSafetyError):
            build_sqs_client(env)
    from hl_analytics.aws import dynamodb_client

    with pytest.raises(LocalSafetyError):
        dynamodb_client("https://dynamodb.us-east-1.amazonaws.com")
