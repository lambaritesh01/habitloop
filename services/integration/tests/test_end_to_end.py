"""The whole LOCAL chain with real services and database roles: simulator -> Integration -> outbox -> Lambda handler ->
Activity -> outbox -> Challenge inbox -> ledger -> lifecycle events. Proves local mechanics only, never AWS behaviour."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from habitloop_common.eventbus import DeliveryError, FileTransport, PostgresInboxTransport
from habitloop_common.outbox_relay import OutboxRelay
from hl_challenge.events import EVENT_TYPES
from sqlalchemy import text

pytestmark = pytest.mark.integration
CH = "/api/challenge/v1"
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


class Setup:
    def __init__(self, world, challenge):
        self.world, self.challenge = world, challenge

    def new_challenge(self, **over):
        owner = self.world.person()
        body = {"name": "Move " + owner.user_id[:6], "visibility": "PUBLIC", "target_value": 3,
                "starts_on": "2026-12-05", "ends_on": "2026-12-15", **over}  # fmt: skip
        r = self.challenge.post(f"{CH}/challenges", json=body, headers=owner.auth)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    def participant(self, challenge_id):
        """A user with a habit, joined to the challenge and connected to the simulator for that habit."""
        me = self.world.person()
        habit = self.world.habit(me)
        r = self.challenge.post(
            f"{CH}/challenges/{challenge_id}/join", json={"habit_id": habit}, headers=me.auth
        )
        assert r.status_code == 201, r.text
        conn, _ = self.world.mapped(me, habit_id=habit)
        return me, habit, conn, r.json()["participation_id"]

    def progress(self, me, challenge_id):
        return self.challenge.get(
            f"{CH}/challenges/{challenge_id}/progress", headers=me.auth
        ).json()

    def deliver_everything(self):
        """Integration outbox -> Lambda -> Activity; Activity outbox -> Challenge inbox; Challenge worker."""
        self.world.integration_relay().drain()
        self.world.activity_relay().drain()
        return self.world.challenge_worker().run_once()


def low_watermark(world, at):
    """The relay's two-step check: commit a fresh transaction id (the floor), then ask for the watermark."""
    db = world.db("relay", "activity.habits")
    with db.system() as c:
        floor = c.execute(text("SELECT pg_current_xact_id()::text")).scalar_one()
    with db.system() as c:
        return c.execute(
            text("SELECT activity.relay_low_watermark(:n, :f)"), {"n": at, "f": floor}
        ).scalar_one()


@pytest.fixture
def s(world, challenge):
    return Setup(world, challenge)


def test_a_simulated_wearable_event_drives_challenge_progress_exactly_once(s, world, rows):
    cid = s.new_challenge()
    me, habit, conn, _pid = s.participant(cid)
    r = world.send(conn, event_id="evt-e2e-000001")
    assert r.status_code == 202
    assert s.progress(me, cid)["progress"] == 0  # committed and persisted, nothing delivered yet
    s.deliver_everything()
    raw = rows("SELECT * FROM integration.raw_events WHERE id = :i", i=r.json()["raw_event_id"])[0]
    assert raw["status"] == "PROCESSED" and raw["outcome_code"] == "COMPLETED"
    assert (
        rows(
            "SELECT status FROM activity.occurrences WHERE habit_id = :h AND local_date = '2026-12-05'",
            h=habit,
        )[0]["status"]
        == "DONE"
    )
    p = s.progress(me, cid)
    assert p["progress"] == 1 and p["entries"][0]["reason"] == "COUNTED"
    # the partner replays the original event, and the handler is asked again: no second log, no second credit
    again = world.send(conn, event_id="evt-e2e-000001")
    assert again.status_code == 200 and again.json()["duplicate"] is True
    with world.db("worker", "integration.raw_events").system() as c:
        assert (
            c.execute(
                text("SELECT integration.worker_replay(:i, :n)"),
                {"i": raw["id"], "n": world.clock.now()},
            ).scalar_one()
            is False
        )
    s.deliver_everything()
    assert s.progress(me, cid)["progress"] == 1
    assert len(rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)) == 1


def test_an_eligible_delayed_correction_counts_and_a_pre_join_activity_does_not(s, world, rows):
    cid = s.new_challenge()
    me, _habit, conn, _pid = s.participant(cid)  # joined 5 Dec 10:00Z
    world.clock.set(
        datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    )  # the 5 Dec occurrence closed yesterday, window still open
    assert (
        world.send(conn, at=T0).status_code == 202
    )  # performed on 5 Dec at 10:00, submitted a day later
    late = s.new_challenge()
    other, _ohabit, oconn, _ = s.participant(late)  # joins NOW (6 Dec 10:00Z)
    world.clock.set(datetime(2026, 12, 6, 12, 0, tzinfo=UTC))
    # an activity performed at 09:00 (before joining), submitted after joining: no retrospective credit
    assert (
        world.send(
            oconn, at=datetime(2026, 12, 6, 9, 0, tzinfo=UTC), event_id="evt-prejoin-001"
        ).status_code
        == 202
    )
    s.deliver_everything()
    mine = s.progress(me, cid)
    assert mine["progress"] == 1 and mine["entries"][0]["reason"] == "COUNTED"
    theirs = s.progress(other, late)
    assert theirs["progress"] == 0 and theirs["entries"][0]["reason"] == "BEFORE_JOIN"


def test_finalisation_waits_for_delivery_however_long_the_relay_was_down(s, world, rows):
    cid = s.new_challenge(
        ends_on="2026-12-05"
    )  # freeze = 6 Dec 23:00Z (24 h after the correction window opens)
    me, _habit, conn, pid = s.participant(cid)
    assert world.send(conn).status_code == 202
    world.integration_relay().drain()  # Activity committed the completion; its event is NOT delivered to Challenge
    freeze = datetime(2026, 12, 6, 23, 0, tzinfo=UTC)
    world.clock.set(
        freeze + timedelta(hours=13)
    )  # 13 hours past the freeze: far beyond any fixed grace period

    class Down:
        name = "down"

        def deliver(self, envelope):
            raise DeliveryError("consumer unavailable")

    db = world.db("relay", "activity.habits")
    sink = PostgresInboxTransport(
        world.db("relay", "challenge.challenges"), "challenge.enqueue_event", world.clock
    )
    relay = OutboxRelay(
        db,
        "activity",
        Down(),
        world.clock,
        max_attempts=50,
        on_watermark=lambda w: sink.record_watermark("activity", w),
    )
    assert (
        relay.run_once().failed >= 1
    )  # delivery fails, yet the watermark is reported - and held back
    worker = world.challenge_worker()
    assert (
        worker.finalize() == 0 and s.progress(me, cid)["finalized"] is False
    )  # held back by the undelivered event
    world.clock.set(world.clock.now() + timedelta(hours=1))
    s.deliver_everything()  # the relay recovers: delivered, applied, and only then finalised
    p = s.progress(me, cid)
    assert p["progress"] == 1 and p["finalized"] is True
    assert (
        rows("SELECT reconciled_at FROM challenge.participations WHERE id = :i", i=pid)[0][
            "reconciled_at"
        ]
        is None
    )


def test_lifecycle_events_for_the_whole_flow_reach_a_consumer_in_order_of_state(
    s, world, rows, tmp_path
):
    cid = s.new_challenge(target_value=1)
    _me, _habit, conn, pid = s.participant(cid)
    world.send(conn)
    s.deliver_everything()
    sink = tmp_path / "events.jsonl"
    db = world.db("relay", "challenge.challenges")
    OutboxRelay(db, "challenge", FileTransport(sink), world.clock).drain()
    events = [json.loads(line) for line in sink.read_text(encoding="utf-8").splitlines()]
    mine = [e for e in events if e["data"].get("participation_id") == pid]
    assert [e["type"] for e in mine] == [
        "challenge.participation.joined",
        "challenge.participation.progressed",
        "challenge.participation.completed",
    ]
    for e in mine:
        EVENT_TYPES[e["type"]].model_validate(e["data"])
    assert [e["data"]["entity_version"] for e in mine] == sorted(
        e["data"]["entity_version"] for e in mine
    )
    assert mine[-1]["data"]["status"] == "COMPLETED" and mine[-1]["data"]["progress"] == 1
    assert pid not in json.dumps([e for e in events if e["data"].get("participation_id") != pid])


def test_the_activity_relay_reports_a_watermark_that_never_passes_an_undelivered_event(
    s, world, rows
):
    cid = s.new_challenge()
    me, _habit, conn, _pid = s.participant(cid)
    world.send(conn)
    world.integration_relay().drain()
    undelivered = rows(
        "SELECT min(occurred_at) AS m FROM activity.outbox WHERE published_at IS NULL AND tenant_id = :t",
        t=me.tenant_id,
    )[0]["m"]
    w = low_watermark(world, world.clock.now() + timedelta(days=30))
    assert w is not None and w <= undelivered  # an unpublished event holds the watermark back
    world.activity_relay().drain()
    later = low_watermark(world, datetime(2027, 1, 1, tzinfo=UTC))
    assert later is not None and later >= undelivered


def test_the_watermark_does_not_advance_while_a_transaction_is_in_flight(world, urls):
    from sqlalchemy import create_engine

    blocker = create_engine(urls["migrator"])
    try:
        with blocker.connect() as c:
            c.execute(
                text("SELECT pg_current_xact_id()")
            )  # assigns a transaction id: a transaction in flight
            assert (
                low_watermark(world, datetime.now(UTC)) is None
            )  # a writer is in flight: delayed, never early
            c.rollback()
        assert low_watermark(world, datetime.now(UTC)) is not None
    finally:
        blocker.dispose()


def test_an_invalid_event_leaves_evidence_and_no_credit(s, world, rows):
    cid = s.new_challenge()
    me, habit, conn, _pid = s.participant(cid)
    sim = world.simulator(conn)
    r = sim.send(
        sim.event(-3, "minutes", occurred_at=world.clock.now(), event_id="evt-badval-0001")
    )
    assert r.status_code == 202
    s.deliver_everything()
    ev = world.client.get("/api/integration/v1/events", headers=me.auth).json()
    assert ev[0]["status"] == "REJECTED" and ev[0]["outcome_code"] == "VALUE_INVALID"
    assert (
        s.progress(me, cid)["progress"] == 0
        and rows("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit) == []
    )
