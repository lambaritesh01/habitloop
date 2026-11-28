"""The real local pipeline: Activity state change -> committed outbox -> relay -> Challenge inbox -> ledger.

Both services run in-process against the real PostgreSQL roles (svc_activity, svc_relay, svc_challenge_worker,
svc_challenge). Proves LOCAL at-least-once delivery only; nothing here talks to EventBridge or any AWS service.
"""

from __future__ import annotations

import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from habitloop_common.database import Database
from habitloop_common.eventbus import DeliveryError, PostgresInboxTransport
from hl_activity.main import create_app as create_activity_app
from hl_activity.maintenance import close_overdue
from hl_activity.relay import Relay
from hl_challenge.upstream import HabitInfo
from hl_challenge.worker import Crash
from sqlalchemy import text

pytestmark = pytest.mark.integration
CH = "/api/challenge/v1"
ACT = "/api/activity/v1"
CLOSES = datetime(2026, 12, 5, 23, 0, tzinfo=UTC)  # end of 5 Dec in Berlin


class ActivityUpstream:
    """The Challenge Service's view of Activity: the REAL Activity API called with the caller's token."""

    def __init__(self, activity: TestClient) -> None:
        self._activity = activity
        self.aliases: dict[str, str] = {}

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        r = self._activity.get(
            f"{ACT}/habits/{habit_id}", headers={"Authorization": f"Bearer {token}"}
        )
        if r.status_code == 404:
            return None
        assert r.status_code == 200, r.text
        body = r.json()
        return HabitInfo(uuid.UUID(body["id"]), body["schedule"]["timezone"], body["status"])

    def alias(self, token: str) -> str:
        return self.aliases[token]


@pytest.fixture
def activity(monkeypatch, urls, keypair, clock):
    monkeypatch.setenv("HL_DB_URL", urls["activity"])
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    application = create_activity_app()
    application.state.clock = clock
    application.state.activity_service._clock = clock
    with TestClient(application, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def env(api, app, activity):
    """Challenge API wired to the real Activity API."""
    upstream = ActivityUpstream(activity)
    app.state.challenge_service._upstream = upstream
    api.upstream = upstream
    return upstream


@pytest.fixture
def relay_parts(urls, clock):
    db = Database(urls["relay"], "activity.habits")
    transport = PostgresInboxTransport(db, "challenge.enqueue_event", clock)
    yield db, transport
    db.dispose()


@pytest.fixture
def relay(relay_parts, clock):
    db, transport = relay_parts
    return Relay(db, transport, clock, max_attempts=3)


class Flow:
    def __init__(self, api, activity, env, owner, me):
        self.api, self.activity, self.env, self.owner, self.me = api, activity, env, owner, me
        env.aliases[me.token] = me.alias

    def habit(self, target="1", tz="Europe/Berlin") -> str:
        r = self.activity.post(
            f"{ACT}/habits",
            json={
                "name": "Move",
                "target_value": target,
                "schedule": {
                    "frequency": "DAILY",
                    "window_start": "07:00",
                    "window_end": "21:00",
                    "timezone": tz,
                },
            },
            headers=self.me.auth,
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def log(self, habit_id, key=None, **body):
        return self.activity.post(
            f"{ACT}/habits/{habit_id}/logs",
            json=body,
            headers={
                **self.me.auth,
                "Idempotency-Key": key or uuid.uuid4().hex,
                "X-Correlation-ID": "corr-flow-1",
            },
        )

    def progress(self, challenge_id) -> dict[str, Any]:
        return self.api.client.get(
            f"{CH}/challenges/{challenge_id}/progress", headers=self.me.auth
        ).json()


@pytest.fixture
def flow(api, activity, env):
    owner, me = api.person(), api.person()
    return Flow(api, activity, env, owner, me)


def outbox(migrator_engine, tenant, event_type=None):
    sql = (
        "SELECT * FROM activity.outbox WHERE tenant_id = :t"
        + (" AND event_type = :e" if event_type else "")
        + " ORDER BY id"
    )
    with migrator_engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), {"t": tenant, "e": event_type}).mappings()]


def inbox(migrator_engine, tenant):
    with migrator_engine.connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                text("SELECT * FROM challenge.inbox WHERE tenant_id = :t ORDER BY id"),
                {"t": tenant},
            ).mappings()
        ]


def join_public(flow, **over):
    ch = flow.api.challenge(flow.owner, **over)
    habit = flow.habit()
    r = flow.api.client.post(
        f"{CH}/challenges/{ch['id']}/join", json={"habit_id": habit}, headers=flow.me.auth
    )
    assert r.status_code == 201, r.text
    return ch, habit, r.json()


def test_activity_change_reaches_challenge_progress_through_the_real_outbox(
    flow, relay, worker, clock, migrator_engine, ledger
):
    ch, habit, joined = join_public(flow)
    clock.advance(timedelta(minutes=1))
    assert flow.log(habit).status_code == 201
    rows = outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")
    assert len(rows) == 1 and rows[0]["published_at"] is None  # committed, not yet delivered
    assert flow.progress(ch["id"])["progress"] == 0  # nothing moves without delivery

    assert relay.run_once().delivered >= 1
    delivered = outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0]
    assert (
        delivered["published_at"] is not None and delivered["transport"] == "local-inbox"
    )  # NOT an AWS publication
    box = [
        r
        for r in inbox(migrator_engine, flow.me.tenant_id)
        if r["event_type"] == "activity.occurrence.completed"
    ]
    assert (
        len(box) == 1
        and box[0]["status"] == "PENDING"
        and str(box[0]["event_id"]) == str(delivered["event_id"])
    )
    assert (
        box[0]["envelope"]["correlation_id"] == "corr-flow-1"
    )  # correlation id travels with the event
    blob = json.dumps(box[0]["envelope"]).lower()
    assert (
        "bearer" not in blob and flow.me.token.lower() not in blob and "eyj" not in blob
    )  # no tokens in events

    assert worker.run_once().applied >= 1
    p = flow.progress(ch["id"])
    assert p["progress"] == 1 and p["entries"][0]["reason"] == "COUNTED"
    entry = ledger(joined["participation_id"])[0]
    assert str(entry["last_event_id"]) == str(delivered["event_id"]) and entry["state_version"] == 2
    # delivering again is harmless
    relay.run_once()
    worker.run_once()
    assert flow.progress(ch["id"])["progress"] == 1


def test_unsubscribed_events_are_acknowledged_locally_but_never_queued(
    flow, relay, migrator_engine
):
    flow.habit()
    relay.drain()
    created = outbox(migrator_engine, flow.me.tenant_id, "activity.habit.created")[0]
    assert created["published_at"] is not None and created["transport"] == "local-inbox"
    assert inbox(migrator_engine, flow.me.tenant_id) == []  # no subscriber, nothing queued


def test_failed_activity_transactions_deliver_nothing(flow, relay, clock, migrator_engine):
    _ch, habit, _ = join_public(flow)
    relay.drain()
    before = len(outbox(migrator_engine, flow.me.tenant_id))
    clock.set(CLOSES + timedelta(hours=24, seconds=1))  # beyond the correction window
    assert flow.log(habit, logged_at="2026-12-05T12:00:00Z").status_code == 409
    assert flow.log(habit, value="0").status_code == 422
    assert flow.log(str(uuid.uuid4())).status_code == 404
    assert (
        len(outbox(migrator_engine, flow.me.tenant_id)) == before
    )  # rolled back: no event exists to deliver
    relay.drain()
    assert [
        r
        for r in inbox(migrator_engine, flow.me.tenant_id)
        if r["event_type"].endswith(("completed", "corrected"))
    ] == []


def test_a_crash_after_delivery_but_before_acknowledgement_is_recovered_idempotently(
    flow, relay_parts, relay, worker, clock, migrator_engine
):
    ch, habit, _ = join_public(flow)
    clock.advance(timedelta(minutes=1))
    flow.log(habit)

    target = outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0]["id"]

    def die(row_id: int) -> None:
        if (
            row_id == target
        ):  # the process dies right after delivering THIS event, before acknowledging it
            raise Crash

    db, transport = relay_parts
    with pytest.raises(Crash):
        Relay(db, transport, clock, before_ack=die).run_once()
    event = outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0]
    assert (
        event["published_at"] is None
    )  # the acknowledgement was rolled back with the transaction ...
    assert (
        len(
            [
                r
                for r in inbox(migrator_engine, flow.me.tenant_id)
                if r["event_type"].endswith("completed")
            ]
        )
        == 1
    )  # ... but delivery had happened
    relay.run_once()  # recovery: redelivery is recognised as a duplicate and the row is finally acknowledged
    assert (
        outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0][
            "published_at"
        ]
        is not None
    )
    assert (
        len(
            [
                r
                for r in inbox(migrator_engine, flow.me.tenant_id)
                if r["event_type"].endswith("completed")
            ]
        )
        == 1
    )
    worker.run_once()
    assert flow.progress(ch["id"])["progress"] == 1  # counted exactly once


def test_failed_deliveries_back_off_are_visible_and_eventually_recover(
    flow, relay_parts, clock, migrator_engine, worker
):
    ch, habit, _ = join_public(flow)
    clock.advance(timedelta(minutes=1))
    flow.log(habit)
    db, real = relay_parts

    class Down:
        name = "local-inbox"

        def deliver(self, envelope):
            raise DeliveryError("simulated outage")

    broken = Relay(db, Down(), clock, max_attempts=3)
    assert broken.run_once().failed >= 1
    row = outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0]
    assert (
        row["attempts"] == 1
        and "simulated outage" in row["last_error"]
        and row["published_at"] is None
    )
    assert row["next_attempt_at"] > clock.now()  # backing off
    assert broken.status().pending >= 1
    good = Relay(db, real, clock)
    good.run_once()  # nothing is due until the backoff has passed
    assert (
        outbox(migrator_engine, flow.me.tenant_id, "activity.occurrence.completed")[0][
            "published_at"
        ]
        is None
    )
    clock.advance(timedelta(minutes=10))
    assert good.run_once().delivered >= 1
    worker.run_once()
    assert flow.progress(ch["id"])["progress"] == 1


def test_persistent_failures_become_dead_letters_visible_in_status(
    flow, relay_parts, clock, migrator_engine
):
    join_public(flow)
    db, _ = relay_parts

    class Down:
        name = "local-inbox"

        def deliver(self, envelope):
            raise DeliveryError("simulated outage")

    broken = Relay(db, Down(), clock, max_attempts=2)
    for _ in range(2):
        broken.run_once()
        clock.advance(timedelta(minutes=10))
    dead = [r for r in outbox(migrator_engine, flow.me.tenant_id) if r["dead_at"] is not None]
    assert dead and all(r["published_at"] is None for r in dead)
    assert broken.status().dead >= len(
        dead
    )  # failure visibility; the row is kept, never silently dropped


def test_replaying_the_whole_outbox_never_double_counts(
    flow, relay, worker, clock, migrator_engine
):
    ch, habit, _ = join_public(flow)
    clock.advance(timedelta(minutes=1))
    flow.log(habit)
    relay.drain(), worker.run_once()
    assert flow.progress(ch["id"])["progress"] == 1
    with migrator_engine.begin() as conn:  # operator replay: mark everything unpublished again
        conn.execute(
            text(
                "UPDATE activity.outbox SET published_at = NULL, transport = NULL WHERE tenant_id = :t"
            ),
            {"t": flow.me.tenant_id},
        )
    relay.drain(), worker.run_once()
    assert flow.progress(ch["id"])["progress"] == 1
    assert (
        len(
            [
                r
                for r in inbox(migrator_engine, flow.me.tenant_id)
                if r["event_type"].endswith("completed")
            ]
        )
        == 1
    )


def test_concurrent_relays_deliver_each_event_and_count_once(
    flow, urls, clock, worker, migrator_engine
):
    ch, habit, _ = join_public(flow, target_value=20)
    for i in range(6):
        clock.advance(timedelta(minutes=1))
        flow.log(
            habit, key=f"concurrent-relay-{i:04d}", value="1"
        )  # target 1/day: only the first completes
    habit2 = flow.habit()
    flow.api.client.post(f"{CH}/challenges/{ch['id']}/leave", headers=flow.me.auth)
    results = []

    def run(_: int) -> None:
        db = Database(urls["relay"], "activity.habits", pool_size=2, max_overflow=0)
        try:
            results.append(
                Relay(
                    db, PostgresInboxTransport(db, "challenge.enqueue_event", clock), clock
                ).drain()
            )
        finally:
            db.dispose()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run, range(4)))
    rows = outbox(migrator_engine, flow.me.tenant_id)
    assert rows and all(r["published_at"] is not None for r in rows)
    assert len(inbox(migrator_engine, flow.me.tenant_id)) == len(
        {str(r["event_id"]) for r in inbox(migrator_engine, flow.me.tenant_id)}
    )
    assert habit2


def test_late_correction_end_to_end(flow, relay, worker, clock, urls, migrator_engine, ledger):
    ch, habit, _joined = join_public(flow)
    clock.set(CLOSES + timedelta(hours=1))
    sched = Database(os.environ["HL_TEST_DB_URL_SCHEDULER"], "activity.habits")
    try:
        assert close_overdue(sched, clock) >= 1  # the day closed as MISSED
    finally:
        sched.dispose()
    relay.drain(), worker.run_once()
    p = flow.progress(ch["id"])
    assert p["progress"] == 0 and [e["status"] for e in p["entries"]] == ["MISSED"]
    clock.set(CLOSES + timedelta(hours=20))  # still inside the 24-hour correction window
    assert flow.log(habit, logged_at="2026-12-05T20:00:00Z").json()["transition"] == "CORRECTED"
    relay.drain(), worker.run_once()
    p = flow.progress(ch["id"])
    assert (
        p["progress"] == 1 and p["entries"][0]["state_version"] == 3 and p["entries"][0]["counted"]
    )


def test_challenge_completes_from_real_activity_events(flow, relay, worker, clock, migrator_engine):
    ch, habit, _ = join_public(flow, target_value=2)
    for day in range(2):
        clock.set(datetime(2026, 12, 5 + day, 10, 0, tzinfo=UTC) + timedelta(minutes=1))
        assert flow.log(habit).status_code == 201
        relay.drain(), worker.run_once()
    p = flow.progress(ch["id"])
    assert p["status"] == "COMPLETED" and p["progress"] == 2 and p["completed_at"]


def test_every_real_event_validates_against_the_committed_contracts_and_the_consumer_model(
    flow, relay_parts, clock, migrator_engine
):
    jsonschema = pytest.importorskip("jsonschema")
    from pathlib import Path

    from hl_activity.relay import to_envelope
    from hl_challenge.worker import Envelope

    _ch, habit, _ = join_public(flow)
    clock.advance(timedelta(minutes=1))
    flow.log(habit)
    contracts = Path(__file__).resolve().parents[3] / "contracts" / "events"
    _db, _ = relay_parts
    with migrator_engine.connect() as conn:
        rows = (
            conn.execute(
                text("SELECT * FROM activity.outbox WHERE tenant_id = :t"), {"t": flow.me.tenant_id}
            )
            .mappings()
            .all()
        )
    assert rows
    for row in rows:
        envelope = to_envelope(
            {
                "out_event_id": row["event_id"], "out_event_type": row["event_type"],
                "out_schema_version": row["schema_version"], "out_tenant_id": row["tenant_id"],
                "out_payload": row["payload"], "out_correlation_id": row["correlation_id"],
                "out_occurred_at": row["occurred_at"],
            }
        )  # fmt: skip
        schema = json.loads(
            (contracts / f"{row['event_type']}.v1.schema.json").read_text(encoding="utf-8")
        )
        jsonschema.validate(json.loads(json.dumps(envelope)), schema)
        if row["event_type"].startswith("activity.occurrence."):
            Envelope.model_validate(
                envelope
            )  # the consumer accepts exactly what the contract publishes
