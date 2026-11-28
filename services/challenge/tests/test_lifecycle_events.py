"""Challenge lifecycle outbox: events are written in the same transaction as the state change, published by the local
relay, valid against their contracts, free of personal data and invisible to the API role."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from habitloop_common.database import Database
from habitloop_common.eventbus import FileTransport
from habitloop_common.outbox_relay import OutboxRelay
from habitloop_common.testing import make_event
from hl_challenge.events import EVENT_TYPES
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.integration
BASE = "/api/challenge/v1"


@pytest.fixture
def outbox(migrator_engine):
    def read(tenants, kind=None):
        sql = (
            "SELECT * FROM challenge.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"
            + (" AND event_type = :k" if kind else "")
            + " ORDER BY id"
        )
        with migrator_engine.connect() as conn:
            return [
                dict(r) for r in conn.execute(text(sql), {"t": list(tenants), "k": kind}).mappings()
            ]

    return read


def setup(api, target=2, **over):
    owner, me = api.person(), api.person()
    ch = api.challenge(owner, target_value=target, **over)
    prog, habit = api.joined(me, ch["id"])
    return owner, me, ch, prog["participation_id"], habit


def done(me, habit, version=2, **kw):
    kw.setdefault("completed_at", "2026-12-06T09:00:00+00:00")
    return make_event(me.tenant_id, me.user_id, habit, kind="completed", version=version, **kw)


def test_creating_a_challenge_and_joining_emit_contract_valid_events(api, outbox):
    owner, me, ch, pid, habit = setup(api)
    created = outbox([owner.tenant_id], "challenge.challenge.created")
    assert (
        len(created) == 1
        and str(created[0]["aggregate_id"]) == ch["id"]
        and str(created[0]["tenant_id"]) == owner.tenant_id
    )
    EVENT_TYPES["challenge.challenge.created"].model_validate(created[0]["payload"])
    assert (
        created[0]["payload"]["entity_version"] == 1
        and created[0]["payload"]["visibility"] == "PUBLIC"
    )
    joined = outbox([me.tenant_id], "challenge.participation.joined")
    assert len(joined) == 1 and str(joined[0]["aggregate_id"]) == pid
    data = EVENT_TYPES["challenge.participation.joined"].model_validate(joined[0]["payload"])
    assert (str(data.user_id), str(data.habit_id), data.status, data.progress) == (
        me.user_id,
        habit,
        "ACTIVE",
        0,
    )
    assert (
        str(data.owner_tenant_id) == owner.tenant_id and str(data.tenant_id) == me.tenant_id
    )  # cross-tenant public join


def test_payloads_carry_no_alias_email_token_or_free_text(api, outbox):
    owner, me, ch, _pid, _habit = setup(api)
    text_out = json.dumps(
        [e["payload"] for e in outbox([owner.tenant_id, me.tenant_id])], default=str
    )
    for secret in (me.alias, owner.alias, me.token, "@", ch["name"], "Bearer"):
        assert secret not in text_out, secret


def test_progress_and_completion_are_events_with_increasing_entity_versions(
    api, enqueue, worker, outbox
):
    _owner, me, _ch, _pid, habit = setup(api, target=2)
    enqueue(done(me, habit))
    worker.run_once()
    enqueue(done(me, habit, local_date="2026-12-07", completed_at="2026-12-07T09:00:00+00:00"))
    worker.run_once()
    progressed = outbox([me.tenant_id], "challenge.participation.progressed")
    assert [e["payload"]["progress"] for e in progressed] == [1, 2]
    versions = [e["payload"]["entity_version"] for e in progressed]
    assert versions == sorted(versions) and len(set(versions)) == 2
    [completed] = outbox([me.tenant_id], "challenge.participation.completed")
    assert completed["payload"]["status"] == "COMPLETED" and completed["payload"]["progress"] == 2
    assert completed["correlation_id"] == "test-corr"  # the upstream correlation id is inherited
    for e in [*progressed, completed]:
        EVENT_TYPES[e["event_type"]].model_validate(e["payload"])


def test_duplicates_and_stale_events_emit_nothing_new(api, enqueue, worker, outbox):
    _owner, me, _ch, _pid, habit = setup(api, target=3)
    e = done(me, habit)
    enqueue(e)
    worker.run_once()
    enqueue(e)  # re-delivery of the same event id
    stale = make_event(
        me.tenant_id, me.user_id, habit, e["data"]["occurrence_id"], kind="completed", version=1
    )
    enqueue(stale)
    worker.run_once()
    assert len(outbox([me.tenant_id], "challenge.participation.progressed")) == 1


def test_leaving_and_cancelling_are_events(api, client, outbox):
    _owner, me, ch, _pid, _habit = setup(api)
    assert client.post(f"{BASE}/challenges/{ch['id']}/leave", headers=me.auth).status_code == 204
    [left] = outbox([me.tenant_id], "challenge.participation.left")
    assert left["payload"]["status"] == "LEFT"
    other = api.person()
    ch2 = api.challenge(other)
    assert (
        client.post(f"{BASE}/challenges/{ch2['id']}/cancel", headers=other.auth).status_code == 200
    )
    [cancelled] = outbox([other.tenant_id], "challenge.challenge.cancelled")
    EVENT_TYPES["challenge.challenge.cancelled"].model_validate(cancelled["payload"])
    assert cancelled["payload"]["entity_version"] == 2  # created = 1, cancelled = 2


def test_finalisation_is_an_event_and_a_late_reconciliation_is_visible(
    api, enqueue, worker, clock, watermark, outbox
):
    _owner, me, _ch, _pid, habit = setup(api, target=1, ends_on="2026-12-10")
    clock.set(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    watermark(clock.now())
    assert worker.finalize() == 1
    [fin] = outbox([me.tenant_id], "challenge.participation.finalised")
    assert fin["payload"]["finalized_at"] is not None and fin["payload"]["reconciled"] is False
    enqueue(make_event(me.tenant_id, me.user_id, habit, kind="corrected", version=3, local_date="2026-12-10",
                       completed_at="2026-12-11T21:00:00+00:00", occurred_at="2026-12-11T21:00:00+00:00"))  # fmt: skip
    worker.run_once()
    last = outbox([me.tenant_id], "challenge.participation.progressed")[-1]
    assert (
        last["payload"]["progress"] == 1
        and last["payload"]["reconciled"] is True
        and last["payload"]["finalized_at"] is not None
    )


def test_the_api_role_cannot_read_or_write_the_outbox(api, svc_engine):
    _owner, _me, _ch, _pid, _habit = setup(api)
    with svc_engine.connect() as conn:
        for sql in ("SELECT * FROM challenge.outbox", "INSERT INTO challenge.outbox (tenant_id, aggregate_type, aggregate_id, event_type, payload, occurred_at) VALUES (gen_random_uuid(), 'x', gen_random_uuid(), 'x', '{}', now())",
                    "DELETE FROM challenge.outbox", "SELECT * FROM challenge.source_watermarks", "SELECT * FROM challenge.relay_claim(1, now())", "SELECT challenge._emit(gen_random_uuid(), 'x', 'x', gen_random_uuid(), '{}', NULL, now())"):  # fmt: skip
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
            conn.rollback()


def test_the_local_relay_publishes_challenge_events_to_a_consumer_file(
    api, urls, clock, tmp_path, outbox
):
    owner, me, _ch, _pid, _habit = setup(api)
    sink = tmp_path / "challenge-events.jsonl"
    db = Database(urls["relay"], "challenge.challenges")
    try:
        relay = OutboxRelay(db, "challenge", FileTransport(sink), clock)
        # claim only our own rows is not possible (the relay is global); other tests' leftovers are published too
        assert relay.drain().delivered >= 2
    finally:
        db.dispose()
    lines = [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]
    mine = [e for e in lines if e["tenant_id"] in (owner.tenant_id, me.tenant_id)]
    assert {e["type"] for e in mine} == {
        "challenge.challenge.created",
        "challenge.participation.joined",
    }
    for e in mine:
        assert (
            set(e)
            == {"event_id", "type", "version", "tenant_id", "correlation_id", "occurred_at", "data"}
            and e["version"] == 1
        )
        EVENT_TYPES[e["type"]].model_validate(e["data"])
    sent = outbox([owner.tenant_id, me.tenant_id])
    assert all(e["published_at"] is not None and e["transport"] == "local-file" for e in sent)


def test_a_failed_publication_keeps_the_event_deliverable(api, urls, clock, outbox):
    from habitloop_common.eventbus import DeliveryError

    class Down:
        name = "down"

        def deliver(self, envelope):
            raise DeliveryError("consumer unavailable")

    owner, me, _ch, _pid, _habit = setup(api)
    db = Database(urls["relay"], "challenge.challenges")
    try:
        relay = OutboxRelay(db, "challenge", Down(), clock, max_attempts=3)
        assert relay.run_once().failed >= 2
        sent = outbox([owner.tenant_id, me.tenant_id])
        assert all(
            e["published_at"] is None
            and e["attempts"] == 1
            and "consumer unavailable" in e["last_error"]
            for e in sent
        )
        clock.set(clock.now() + timedelta(minutes=10))

        class Up:
            name = "up"

            def deliver(self, envelope):
                return "ok"

        assert (
            OutboxRelay(db, "challenge", Up(), clock).drain().delivered >= 2
        )  # the same rows are delivered afterwards
    finally:
        db.dispose()
    assert all(e["published_at"] is not None for e in outbox([owner.tenant_id, me.tenant_id]))
