"""Outbox publication through the local Lambda transport, retries, interruption, replay and the Lambda input shapes.

Local delivery proves at-least-once mechanics against the real handler code only; it says nothing about EventBridge, SQS
or Lambda behaviour in AWS (see docs/INTEGRATION_SERVICE.md for the three distinct failure mechanisms).
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from habitloop_common.eventbus import DeliveryError
from hl_integration.lambda_handler import make_handler
from hl_integration.normalizer import Processor, WorkerRepository
from hl_integration.relay import LocalLambdaTransport, build_relay
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.integration


def box(rows, raw_id):
    return rows("SELECT * FROM integration.outbox WHERE aggregate_id = :i ORDER BY id", i=raw_id)


def raw(rows, raw_id):
    return rows("SELECT * FROM integration.raw_events WHERE id = :i", i=raw_id)[0]


def send(world, conn, **kw):
    r = world.send(conn, **kw)
    assert r.status_code == 202, r.text
    return r.json()["raw_event_id"]


class Flaky(WorkerRepository):
    broken = True

    def apply_activity_log(self, ev, event, correlation):
        if self.broken:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return super().apply_activity_log(ev, event, correlation)


def test_the_local_relay_delivers_through_the_real_handler_and_records_the_transport(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = send(world, conn, event_id="evt-relay-0001")
    result = world.integration_relay().drain()
    assert (result.delivered, result.failed) == (1, 0)
    [b] = box(rows, raw_id)
    assert (
        b["published_at"] == world.clock.now()
        and b["transport"] == "local-lambda"
        and b["attempts"] == 1
    )
    assert raw(rows, raw_id)["status"] == "PROCESSED"
    assert len(rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)) == 1
    assert world.integration_relay().drain().delivered == 0  # nothing left


def test_the_correlation_id_survives_ingestion_outbox_lambda_and_the_activity_event(world, rows):
    import json as _json

    from hl_integration.security import sign

    me = world.person()
    conn, _habit = world.mapped(me)
    sim = world.simulator(conn)
    body = _json.dumps(
        sim.event(30, "minutes", occurred_at=world.clock.now(), event_id="evt-corr-00001")
    ).encode()
    ts = int(world.clock.now().timestamp())
    r = world.client.post(
        "/api/integration/v1/partners/habitloop-connect/events", content=body,
        headers={"X-HL-Key-Id": conn["key_id"], "X-HL-Timestamp": str(ts), "X-HL-Signature": sign(conn["signing_secret"], ts, body), "X-Correlation-ID": "corr-chain-0001"},
    )  # fmt: skip
    raw_id = r.json()["raw_event_id"]
    assert (
        raw(rows, raw_id)["correlation_id"] == "corr-chain-0001"
        and box(rows, raw_id)[0]["correlation_id"] == "corr-chain-0001"
    )
    world.integration_relay().drain()
    [ev] = rows(
        "SELECT * FROM activity.outbox WHERE tenant_id = :t AND event_type = 'activity.occurrence.completed'",
        t=me.tenant_id,
    )
    assert ev["correlation_id"] == "corr-chain-0001"


def test_a_consumer_interruption_after_processing_is_redelivered_without_duplicate_credit(
    world, rows
):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = send(world, conn)

    def interrupt(_outbox_id):
        raise RuntimeError("relay process died after the handler finished")

    with pytest.raises(RuntimeError):
        world.integration_relay(before_ack=interrupt).run_once()
    assert (
        box(rows, raw_id)[0]["published_at"] is None and raw(rows, raw_id)["status"] == "PROCESSED"
    )  # processed, never acknowledged
    again = world.integration_relay().drain()
    assert again.delivered == 1  # redelivered; the handler answers DUPLICATE
    assert box(rows, raw_id)[0]["published_at"] is not None
    assert len(rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)) == 1


def test_handler_execution_failures_are_retried_with_backoff_then_dead_lettered_by_the_relay(
    world, rows
):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = send(world, conn)

    def exploding(event, context):
        raise RuntimeError("handler crashed")

    relay = build_relay(
        world.db("relay", "integration.raw_events"), exploding, world.clock, max_attempts=3
    )
    assert relay.run_once().failed == 1
    assert relay.run_once().failed == 0  # inside the backoff window nothing is claimable
    world.clock.set(world.clock.now() + timedelta(seconds=10))
    assert relay.run_once().failed == 1
    world.clock.set(world.clock.now() + timedelta(seconds=60))
    r = relay.run_once()
    assert (r.failed, r.dead) == (1, 1)
    [b] = box(rows, raw_id)
    assert (
        b["dead_at"] is not None
        and b["published_at"] is None
        and "RuntimeError" in b["last_error"]
        and "handler crashed" not in b["last_error"]
    )
    assert relay.status().dead == 1
    assert rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit) == []


def test_processing_retries_and_delivery_retries_are_separate_mechanisms(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = send(world, conn)
    flaky = Flaky(world.db("worker", "integration.raw_events"))
    relay = world.integration_relay(Processor(flaky, world.clock, max_attempts=3))
    for _ in range(
        2
    ):  # attempts 1 and 2: the handler signals a retry, the relay records a failed delivery
        assert relay.run_once().failed == 1
        world.clock.set(world.clock.now() + timedelta(seconds=30))
    assert raw(rows, raw_id)["attempts"] == 2 and raw(rows, raw_id)["status"] == "RETRY"
    r = (
        relay.run_once()
    )  # attempt 3 exhausts the PROCESSING budget: the event is consumed and the raw event is DEAD
    assert (r.delivered, r.failed) == (1, 0)
    assert (
        raw(rows, raw_id)["status"] == "DEAD" and box(rows, raw_id)[0]["published_at"] is not None
    )
    flaky.broken = False
    with world.db("worker", "integration.raw_events").system() as c:
        assert (
            c.execute(
                text("SELECT integration.worker_replay(:i, :now)"),
                {"i": raw_id, "now": world.clock.now()},
            ).scalar_one()
            is True
        )
    assert relay.drain().delivered == 1 and raw(rows, raw_id)["status"] == "PROCESSED"
    assert (
        len(box(rows, raw_id)) == 2
        and len(rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)) == 1
    )


def test_an_unsupported_schema_version_is_consumed_not_retried(world, rows):
    handler = make_handler(world.processor())
    transport = LocalLambdaTransport(handler, world.clock)
    out = transport.deliver(
        {
            "event_id": "x",
            "type": "integration.event.received",
            "version": 2,
            "tenant_id": "t",
            "data": {},
        }
    )
    assert out == "INVALID_ENVELOPE"


# ---- the Lambda input shapes -------------------------------------------------------------------------------------------------
def eb_event(envelope):
    return {
        "version": "0",
        "id": "aws-id",
        "detail-type": envelope["type"],
        "source": "habitloop.integration",
        "detail": envelope,
    }


def envelope_of(rows, raw_id):
    b = box(rows, raw_id)[0]
    return {"event_id": str(b["event_id"]), "type": b["event_type"], "version": b["schema_version"], "tenant_id": str(b["tenant_id"]),
            "correlation_id": b["correlation_id"], "occurred_at": b["occurred_at"].isoformat(), "data": b["payload"]}  # fmt: skip


def test_the_eventbridge_shape_returns_the_outcome_and_a_bare_envelope_is_accepted(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    raw_id = send(world, conn)
    handler = make_handler(world.processor())
    out = handler(eb_event(envelope_of(rows, raw_id)), None)
    assert (
        out["outcome"] == "PROCESSED"
        and out["code"] == "COMPLETED"
        and out["raw_event_id"] == raw_id
    )
    assert handler(envelope_of(rows, raw_id), None)["outcome"] == "DUPLICATE"


def test_the_sqs_shape_reports_only_transient_failures_as_batch_item_failures(world, rows):
    me, other, third = world.person(), world.person(), world.person()
    c1, _ = world.mapped(me)
    c2, _ = world.mapped(other)
    ok_id = send(world, c1, event_id="evt-sqs-ok-0001")
    bad = world.simulator(c2)  # an invalid business event: permanent, never a batch failure
    bad_id = (
        world.simulator(c2)
        .send(
            {**bad.event(-1, "minutes", occurred_at=world.clock.now(), event_id="evt-sqs-bad-001")}
        )
        .json()["raw_event_id"]
    )
    c3, _ = world.mapped(third)
    flaky_id = send(world, c3, event_id="evt-sqs-flaky-01")
    flaky = Flaky(world.db("worker", "integration.raw_events"))

    class Selective(WorkerRepository):
        def apply_activity_log(self, ev, event, correlation):
            return (
                flaky.apply_activity_log(ev, event, correlation)
                if str(ev.id) == flaky_id
                else super().apply_activity_log(ev, event, correlation)
            )

    handler = make_handler(
        Processor(
            Selective(world.db("worker", "integration.raw_events")), world.clock, max_attempts=5
        )
    )
    records = [
        {
            "messageId": f"m{i}",
            "eventSource": "aws:sqs",
            "body": json.dumps(eb_event(envelope_of(rows, rid))),
        }
        for i, rid in enumerate((ok_id, bad_id, flaky_id))
    ]
    records.append({"messageId": "m-garbage", "eventSource": "aws:sqs", "body": "{not json"})
    result = handler({"Records": records}, None)
    assert result["batchItemFailures"] == [
        {"itemIdentifier": "m2"}
    ]  # only the transient failure is retried
    assert [x["outcome"] for x in result["results"]] == [
        "PROCESSED",
        "REJECTED",
        "INVALID_ENVELOPE",
    ]
    assert (
        raw(rows, bad_id)["outcome_code"] == "VALUE_INVALID"
        and raw(rows, flaky_id)["status"] == "RETRY"
    )


def test_the_deployed_entry_point_builds_its_dependencies_lazily_and_needs_configuration(
    monkeypatch,
):
    import hl_integration.lambda_handler as module

    monkeypatch.setattr(module, "_default", None)
    monkeypatch.delenv("HL_INTEGRATION_WORKER_DB_URL", raising=False)
    with pytest.raises(RuntimeError, match="HL_INTEGRATION_WORKER_DB_URL"):
        module.handler({}, None)


def test_delivery_error_text_never_contains_payload_data(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    send(world, conn, event_id="evt-secret-0001")
    transport = LocalLambdaTransport(
        lambda e, c: (_ for _ in ()).throw(RuntimeError("payload evt-secret-0001")), world.clock
    )
    with pytest.raises(DeliveryError) as exc:
        transport.deliver({"type": "integration.event.received"})
    assert "evt-secret-0001" not in str(exc.value)
