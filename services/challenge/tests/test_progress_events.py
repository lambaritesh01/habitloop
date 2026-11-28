"""Progress ledger and event consumption: ADR-016 semantics, idempotency, ordering, retries, replay, freezing."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from habitloop_common.database import Database
from habitloop_common.testing import make_event
from hl_challenge.worker import Crash, Worker
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration
BASE = "/api/challenge/v1"


def setup(api, target=3, **over):
    """A public challenge (5-15 Dec) and one participant who joined at T0 (5 Dec 10:00Z, Berlin habit)."""
    owner, me = api.person(), api.person()
    ch = api.challenge(owner, target_value=target, **over)
    prog, habit = api.joined(me, ch["id"])
    return me, ch, prog["participation_id"], habit


def progress(client, who, challenge_id):
    return client.get(f"{BASE}/challenges/{challenge_id}/progress", headers=who.auth).json()


def ev(me, habit, occurrence_id=None, **kw):
    return make_event(me.tenant_id, me.user_id, habit, occurrence_id, **kw)


def test_a_done_occurrence_counts_exactly_once(api, client, enqueue, worker, ledger):
    me, ch, pid, habit = setup(api)
    e = ev(me, habit, kind="completed", version=2)
    assert enqueue(e) == "ENQUEUED"
    assert worker.run_once().applied >= 1
    p = progress(client, me, ch["id"])
    assert (
        p["progress"] == 1 and p["entries"][0]["counted"] and p["entries"][0]["reason"] == "COUNTED"
    )
    assert enqueue(e) == "DUPLICATE"  # re-delivery of the same event id
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1
    assert len(ledger(pid)) == 1


def test_a_missed_occurrence_never_counts(api, client, enqueue, worker, ledger):
    me, ch, pid, habit = setup(api)
    enqueue(
        ev(
            me,
            habit,
            kind="missed",
            version=2,
            completed_at=None,
            occurred_at="2026-12-07T00:30:00+00:00",
        )
    )
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert p["progress"] == 0
    assert [(r["status"], r["counted"], r["reason"]) for r in ledger(pid)] == [
        ("MISSED", False, "NOT_DONE")
    ]


def test_an_eligible_late_correction_raises_progress(api, client, enqueue, worker, ledger):
    me, ch, pid, habit = setup(api)
    occ = str(uuid.uuid4())
    enqueue(
        ev(
            me,
            habit,
            occ,
            kind="missed",
            version=2,
            completed_at=None,
            occurred_at="2026-12-07T00:30:00+00:00",
        )
    )
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 0
    enqueue(
        ev(me, habit, occ, kind="corrected", version=3, completed_at="2026-12-07T08:00:00+00:00")
    )
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert p["progress"] == 1 and [r["state_version"] for r in ledger(pid)] == [
        3
    ]  # one row per occurrence, newest version


def test_completions_before_joining_earn_no_credit(api, client, enqueue, worker, ledger):
    me, ch, pid, habit = setup(api)  # joined 5 Dec 10:00Z
    occ = str(uuid.uuid4())
    enqueue(
        ev(
            me,
            habit,
            occ,
            kind="completed",
            version=2,
            local_date="2026-12-05",
            completed_at="2026-12-05T09:00:00+00:00",
        )
    )
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 0
    assert [(r["counted"], r["reason"]) for r in ledger(pid)] == [(False, "BEFORE_JOIN")]
    # an occurrence completed AFTER joining the same day does count
    enqueue(
        ev(
            me,
            habit,
            kind="completed",
            version=2,
            local_date="2026-12-05",
            completed_at="2026-12-05T10:00:00+00:00",
        )
    )
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1


def test_occurrences_outside_the_inclusive_window_do_not_count(
    api, client, enqueue, worker, ledger
):
    me, ch, _pid, habit = setup(api)
    for local_date, completed in (
        ("2026-12-04", "2026-12-05T11:00:00+00:00"),
        ("2026-12-16", "2026-12-16T09:00:00+00:00"),
    ):
        enqueue(
            ev(
                me,
                habit,
                kind="completed",
                version=2,
                local_date=local_date,
                completed_at=completed,
            )
        )
    for local_date in ("2026-12-05", "2026-12-15"):  # both boundary days are inside the window
        enqueue(
            ev(
                me,
                habit,
                kind="completed",
                version=2,
                local_date=local_date,
                completed_at="2026-12-05T11:00:00+00:00",
            )
        )
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert p["progress"] == 2 and sorted(e["local_date"] for e in p["entries"]) == [
        "2026-12-05",
        "2026-12-15",
    ]


def test_events_for_other_habits_users_or_tenants_do_not_match(
    api, client, enqueue, worker, ledger
):
    me, ch, pid, habit = setup(api)
    other = api.person()
    enqueue(ev(me, str(uuid.uuid4())))  # another habit of mine
    enqueue(make_event(me.tenant_id, other.user_id, habit))  # same habit id, other user
    enqueue(make_event(other.tenant_id, me.user_id, habit))  # same user and habit id, other tenant
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 0 and ledger(pid) == []


def test_one_event_updates_every_challenge_the_habit_joined(api, client, enqueue, worker):
    owner, me = api.person(), api.person()
    habit = api.upstream.add(me)
    a, b = api.challenge(owner), api.challenge(owner)
    api.join(me, a["id"], habit), api.join(me, b["id"], habit)
    enqueue(ev(me, habit))
    worker.run_once()
    assert (
        progress(client, me, a["id"])["progress"] == progress(client, me, b["id"])["progress"] == 1
    )


def test_a_later_version_is_never_overwritten_by_an_older_one(api, client, enqueue, worker, ledger):
    me, ch, pid, habit = setup(api)
    occ = str(uuid.uuid4())
    # delivery order: corrected (v3) first, the older missed (v2) afterwards
    enqueue(
        ev(me, habit, occ, kind="corrected", version=3, completed_at="2026-12-07T08:00:00+00:00")
    )
    enqueue(
        ev(
            me,
            habit,
            occ,
            kind="missed",
            version=2,
            completed_at=None,
            occurred_at="2026-12-07T00:30:00+00:00",
        )
    )
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1
    assert [(r["state_version"], r["status"]) for r in ledger(pid)] == [(3, "DONE")]


def test_two_different_states_claiming_one_version_are_rejected(
    api, client, enqueue, worker, ledger
):
    me, ch, pid, habit = setup(api)
    occ = str(uuid.uuid4())
    enqueue(ev(me, habit, occ, kind="completed", version=2))
    worker.run_once()
    enqueue(
        ev(me, habit, occ, kind="completed", version=2, completed_at="2026-12-06T10:00:00+00:00")
    )  # same version, other state
    result = worker.run_once()
    assert result.dead == 1
    assert progress(client, me, ch["id"])["progress"] == 1 and ledger(pid)[0][
        "completed_at"
    ] == datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    assert worker.status().dead >= 1


def test_an_event_id_reused_with_a_different_payload_is_refused(api, enqueue):
    me, _ch, _pid, habit = setup(api)
    e = ev(me, habit)
    enqueue(e)
    forged = {**e, "data": {**e["data"], "state_version": 9}}
    with pytest.raises(DBAPIError) as caught:
        enqueue(forged)
    assert caught.value.orig.sqlstate == "HL330"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["data"].pop("occurrence_id"),
        lambda e: e["data"].update(state_version="x"),
        lambda e: e["data"].update(status="OPEN"),
        lambda e: e.update(version=2),
        lambda e: e["data"].update(
            status="MISSED", completed_at=None
        ),  # type says completed, state says missed
    ],
)
def test_contract_violations_are_dead_lettered_not_retried(api, client, enqueue, worker, mutate):
    me, ch, _pid, habit = setup(api)
    e = ev(me, habit)
    mutate(e)
    enqueue(e)
    result = worker.run_once()
    assert result.dead == 1 and result.retried == 0
    assert progress(client, me, ch["id"])["progress"] == 0


def test_unsubscribed_and_malformed_envelopes_are_refused_at_the_boundary(
    api, enqueue, migrator_engine
):
    me, _ch, _pid, habit = setup(api)
    assert enqueue({**ev(me, habit), "type": "activity.habit.created"}) == "NOT_SUBSCRIBED"
    for broken in (
        {"type": "activity.occurrence.completed"},
        {**ev(me, habit), "event_id": "nope"},
        {**ev(me, habit), "data": []},
    ):
        with pytest.raises(DBAPIError) as caught:
            enqueue(broken)
        assert caught.value.orig.sqlstate == "HL334"


def test_reaching_the_target_completes_the_participation(api, client, enqueue, worker):
    me, ch, _pid, habit = setup(api, target=2)
    enqueue(ev(me, habit, local_date="2026-12-06", completed_at="2026-12-06T09:00:00+00:00"))
    enqueue(ev(me, habit, local_date="2026-12-07", completed_at="2026-12-07T09:00:00+00:00"))
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert (
        p["status"] == "COMPLETED"
        and p["progress"] == 2
        and p["completed_at"].startswith("2026-12-07T09:00")
    )
    enqueue(ev(me, habit, local_date="2026-12-08", completed_at="2026-12-08T09:00:00+00:00"))
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert (
        p["status"] == "COMPLETED" and p["progress"] == 3
    )  # COMPLETED is sticky; progress keeps counting until the freeze
    assert (
        client.post(f"{BASE}/challenges/{ch['id']}/leave", headers=me.auth).json()["code"]
        == "COMPLETED_CANNOT_LEAVE"
    )


def test_completion_is_a_participation_status_not_an_occurrence_state(
    api, client, enqueue, worker, ledger
):
    me, ch, pid, habit = setup(api, target=1)
    enqueue(ev(me, habit))
    worker.run_once()
    assert progress(client, me, ch["id"])["status"] == "COMPLETED"
    assert {r["status"] for r in ledger(pid)} <= {
        "DONE",
        "MISSED",
    }  # the occurrence itself stays DONE


def test_cancelled_challenges_and_left_participants_stop_counting(api, client, enqueue, worker):
    owner, me, quitter = api.person(), api.person(), api.person()
    ch = api.challenge(owner)
    _p1, h1 = api.joined(me, ch["id"])
    _p2, h2 = api.joined(quitter, ch["id"])
    client.post(f"{BASE}/challenges/{ch['id']}/leave", headers=quitter.auth)
    enqueue(ev(quitter, h2))
    enqueue(ev(me, h1, local_date="2026-12-06"))
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1
    client.post(f"{BASE}/challenges/{ch['id']}/cancel", headers=owner.auth)
    enqueue(ev(me, h1, local_date="2026-12-07"))
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1  # progress is preserved, not advanced


# ---- freeze, delayed delivery and finalisation ------------------------------------------------------------------
def test_the_freeze_boundary_is_inclusive_and_uses_the_state_change_time_not_delivery_time(
    api, client, enqueue, worker, clock, ledger
):
    me, ch, _pid, habit = setup(api, ends_on="2026-12-10")  # Berlin: freeze = 2026-12-11T23:00Z
    freeze = datetime(2026, 12, 11, 23, 0, tzinfo=UTC)
    clock.set(freeze + timedelta(days=3))  # delivery happens long after the freeze
    on_time = ev(
        me,
        habit,
        local_date="2026-12-10",
        completed_at="2026-12-11T22:59:00+00:00",
        occurred_at=freeze.isoformat(),
        kind="corrected",
        version=3,
    )
    too_late = ev(
        me,
        habit,
        local_date="2026-12-09",
        completed_at="2026-12-11T23:00:01+00:00",
        occurred_at=(freeze + timedelta(seconds=1)).isoformat(),
        kind="corrected",
        version=3,
    )
    enqueue(on_time), enqueue(too_late)
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert p["progress"] == 1 and [e["local_date"] for e in p["entries"]] == [
        "2026-12-10"
    ]  # valid delayed correction kept
    assert p["freeze_at"].startswith("2026-12-11T23:00")


def test_finalisation_needs_the_delivery_watermark_not_a_fixed_delay(
    api, client, enqueue, worker, clock, participation, watermark
):
    me, ch, pid, habit = setup(api, ends_on="2026-12-10")
    freeze = datetime(2026, 12, 11, 23, 0, tzinfo=UTC)
    clock.set(
        freeze + timedelta(hours=6)
    )  # long after the freeze: wall-clock time alone never finalises
    assert worker.finalize() == 0  # no watermark has been reported yet
    watermark(
        freeze - timedelta(minutes=1)
    )  # delivery has only caught up to just BEFORE the freeze
    assert worker.finalize() == 0
    watermark(
        freeze
    )  # the boundary is exclusive: events AT the freeze instant may still be in flight
    assert worker.finalize() == 0
    watermark(freeze + timedelta(seconds=1))
    enqueue(
        ev(
            me,
            habit,
            local_date="2026-12-10",
            completed_at="2026-12-11T20:00:00+00:00",
            occurred_at="2026-12-11T20:00:00+00:00",
            kind="corrected",
            version=3,
        )
    )
    assert worker.finalize() == 0  # an eligible event is delivered but not yet applied
    worker.process_one()
    assert worker.finalize() >= 1 and participation(pid)["finalized_at"] is not None
    assert progress(client, me, ch["id"])["finalized"] is True


def test_delivery_delayed_far_beyond_fifteen_minutes_still_counts_and_blocks_finalisation(
    api, client, enqueue, worker, clock, participation, watermark
):
    """Committed before the freeze, delivered 3 hours after it: not excluded, and the participation is not
    finalised meanwhile because the relay's watermark (held back by the undelivered event) never passed it."""
    me, ch, pid, habit = setup(api, ends_on="2026-12-10")
    freeze = datetime(2026, 12, 11, 23, 0, tzinfo=UTC)
    committed = datetime(
        2026, 12, 11, 22, 59, tzinfo=UTC
    )  # one minute before the correction deadline
    clock.set(freeze + timedelta(hours=3))
    watermark(
        committed
    )  # the relay reports: oldest undelivered event is the one committed at 22:59
    assert (
        worker.finalize() == 0
    )  # three hours past the freeze, yet NOT final: an event is still undelivered
    enqueue(
        ev(
            me,
            habit,
            local_date="2026-12-10",
            completed_at=committed.isoformat(),
            occurred_at=committed.isoformat(),
            kind="corrected",
            version=3,
        )
    )
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 1  # applied despite the 3 h delivery delay
    watermark(clock.now())  # delivery has caught up
    assert worker.finalize() >= 1 and participation(pid)["reconciled_at"] is None


def test_an_eligible_event_arriving_after_finalisation_is_applied_and_marked_reconciled(
    api, client, enqueue, worker, clock, participation, watermark
):
    me, _ch, pid, habit = setup(api, ends_on="2026-12-10")
    clock.set(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    watermark(clock.now())
    assert worker.finalize() >= 1
    enqueue(
        ev(
            me,
            habit,
            local_date="2026-12-10",
            completed_at="2026-12-11T21:00:00+00:00",
            occurred_at="2026-12-11T21:00:00+00:00",
            kind="corrected",
            version=3,
        )
    )
    worker.run_once()
    row = participation(pid)
    assert (
        row["progress"] == 1 and row["reconciled_at"] is not None
    )  # committed before the freeze, delivered after (e.g. replayed from a dead letter)


def test_a_dead_lettered_event_inside_the_window_blocks_finalisation_until_replayed(
    api, enqueue, worker, clock, participation, watermark, migrator_engine
):
    me, _ch, pid, habit = setup(api, ends_on="2026-12-10")
    clock.set(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    watermark(clock.now())
    e = ev(
        me,
        habit,
        local_date="2026-12-10",
        completed_at="2026-12-11T21:00:00+00:00",
        occurred_at="2026-12-11T21:00:00+00:00",
        kind="corrected",
        version=3,
    )
    enqueue(e)
    with (
        migrator_engine.begin() as conn
    ):  # an operator-visible dead letter (as after 5 failed attempts)
        conn.execute(
            text("UPDATE challenge.inbox SET status = 'DEAD' WHERE event_id = CAST(:i AS uuid)"),
            {"i": e["event_id"]},
        )
    assert worker.finalize() == 0 and participation(pid)["finalized_at"] is None


def test_an_activity_done_before_joining_earns_no_credit_even_when_delivered_late(
    api, client, enqueue, worker, clock
):
    """The device time AND the trusted state-change time must both be at or after the participation start."""
    me, ch, _pid, habit = setup(api)  # joined at T0 = 2026-12-05 10:00Z
    before_join = datetime(2026, 12, 5, 9, 59, tzinfo=UTC)
    clock.set(datetime(2026, 12, 6, 12, 0, tzinfo=UTC))  # delivered a day later
    enqueue(
        ev(
            me,
            habit,
            local_date="2026-12-05",
            completed_at=before_join.isoformat(),
            occurred_at=before_join.isoformat(),
            kind="completed",
            version=2,
        )
    )
    # skew exploit: the device claims 10:01 (inside the 2-minute future tolerance) but the state change
    # was committed at 09:59, before joining
    skew = ev(
        me,
        habit,
        local_date="2026-12-05",
        completed_at="2026-12-05T10:01:00+00:00",
        occurred_at=before_join.isoformat(),
        kind="corrected",
        version=3,
    )
    enqueue(skew)
    worker.run_once()
    p = progress(client, me, ch["id"])
    assert p["progress"] == 0 and p["entries"][0]["reason"] == "BEFORE_JOIN"


# ---- reliability: retry, interruption, concurrency -----------------------------------------------------------------
def test_a_transaction_failure_rolls_everything_back_and_the_event_is_retried(
    api, client, enqueue, urls, clock, ledger, migrator_engine
):
    me, ch, pid, habit = setup(api)
    e = ev(me, habit)
    enqueue(e)

    def boom(_: int) -> None:
        raise RuntimeError("simulated failure after applying, before commit")

    db = Database(urls["worker"], "challenge.challenges")
    try:
        flaky = Worker(db, clock, max_attempts=3, before_commit=boom)
        assert flaky.process_one() == "RETRY"
        assert (
            ledger(pid) == [] and progress(client, me, ch["id"])["progress"] == 0
        )  # nothing leaked
        with migrator_engine.connect() as conn:
            attempts, status = conn.execute(
                text("SELECT attempts, status FROM challenge.inbox WHERE event_id = :e"),
                {"e": e["event_id"]},
            ).one()
            processed = conn.execute(
                text("SELECT count(*) FROM challenge.processed_events WHERE event_id = :e"),
                {"e": e["event_id"]},
            ).scalar_one()
        assert (attempts, status, processed) == (1, "PENDING", 0)
        assert Worker(db, clock).process_one() is None  # backing off: not due yet
        clock.advance(timedelta(minutes=10))
        assert Worker(db, clock).process_one() == "APPLIED"
        assert progress(client, me, ch["id"])["progress"] == 1
    finally:
        db.dispose()


def test_repeated_failures_end_in_a_visible_dead_letter(api, enqueue, urls, clock, migrator_engine):
    me, _ch, _pid, habit = setup(api)
    e = ev(me, habit)
    enqueue(e)

    def boom(_: int) -> None:
        raise RuntimeError("always failing")

    db = Database(urls["worker"], "challenge.challenges")
    try:
        flaky = Worker(db, clock, max_attempts=3, before_commit=boom)
        for _ in range(3):
            assert flaky.process_one() == "RETRY"
            clock.advance(timedelta(minutes=10))
        with migrator_engine.connect() as conn:
            status, err = conn.execute(
                text("SELECT status, last_error FROM challenge.inbox WHERE event_id = :e"),
                {"e": e["event_id"]},
            ).one()
        assert status == "DEAD" and "RuntimeError" in err
        assert flaky.process_one() is None  # a dead letter is never claimed again
    finally:
        db.dispose()


def test_a_crashed_consumer_leaves_the_event_for_replay_without_double_counting(
    api, client, enqueue, urls, clock, ledger, migrator_engine
):
    me, ch, pid, habit = setup(api)
    e = ev(me, habit)
    enqueue(e)

    def die(_: int) -> None:
        raise Crash

    db = Database(urls["worker"], "challenge.challenges")
    try:
        with pytest.raises(Crash):
            Worker(db, clock, before_commit=die).process_one()
        with migrator_engine.connect() as conn:
            row = conn.execute(
                text("SELECT status, attempts FROM challenge.inbox WHERE event_id = :e"),
                {"e": e["event_id"]},
            ).one()
        assert tuple(row) == ("PENDING", 0) and ledger(pid) == []
        assert Worker(db, clock).process_one() == "APPLIED"
        assert Worker(db, clock).process_one() is None
        assert progress(client, me, ch["id"])["progress"] == 1 and len(ledger(pid)) == 1
    finally:
        db.dispose()


def test_concurrent_consumers_never_double_count(api, client, enqueue, urls, clock, ledger):
    me, ch, pid, habit = setup(api, target=40, ends_on="2026-12-30")
    events = [
        ev(
            me,
            habit,
            local_date=f"2026-12-{6 + i % 20:02d}",
            completed_at=f"2026-12-06T{9 + i % 10:02d}:00:00+00:00",
        )
        for i in range(24)
    ]
    unique_days = len({e["data"]["occurrence_id"] for e in events})
    for e in events:
        enqueue(e)
        enqueue(e)  # every event delivered twice as well
    results = []

    def consume(_: int) -> int:
        db = Database(urls["worker"], "challenge.challenges", pool_size=1, max_overflow=0)
        try:
            r = Worker(db, clock, max_attempts=5).run_once()
            results.append(r)
            return r.applied
        finally:
            db.dispose()

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(consume, range(6)))
    Worker(
        Database(urls["worker"], "challenge.challenges"), clock
    ).run_once()  # pick up anything a race deferred
    p = progress(client, me, ch["id"])
    assert p["progress"] == unique_days == 24 and len(ledger(pid)) == 24
    assert all(r.dead == 0 for r in results)


def test_concurrent_events_for_one_occurrence_converge_on_the_newest_version(
    api, client, enqueue, urls, clock, ledger
):
    me, ch, pid, habit = setup(api)
    occ = str(uuid.uuid4())
    enqueue(
        ev(
            me,
            habit,
            occ,
            kind="missed",
            version=2,
            completed_at=None,
            occurred_at="2026-12-07T00:30:00+00:00",
        )
    )
    enqueue(
        ev(me, habit, occ, kind="corrected", version=3, completed_at="2026-12-07T08:00:00+00:00")
    )

    def consume(_: int) -> None:
        db = Database(urls["worker"], "challenge.challenges", pool_size=1, max_overflow=0)
        try:
            Worker(db, clock).run_once()
        finally:
            db.dispose()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(consume, range(2)))
    assert progress(client, me, ch["id"])["progress"] == 1 and [
        r["state_version"] for r in ledger(pid)
    ] == [3]


def test_progress_is_recomputed_from_the_ledger_not_incremented(
    api, client, enqueue, worker, migrator_engine
):
    me, ch, pid, habit = setup(api)
    enqueue(ev(me, habit, local_date="2026-12-06"))
    enqueue(ev(me, habit, local_date="2026-12-07"))
    worker.run_once()
    with migrator_engine.begin() as conn:  # corrupt the derived aggregate on purpose
        conn.execute(
            text("UPDATE challenge.participations SET progress = 99 WHERE id = :p"), {"p": pid}
        )
    enqueue(ev(me, habit, local_date="2026-12-08"))
    worker.run_once()
    assert progress(client, me, ch["id"])["progress"] == 3  # self-heals from the ledger (2 + 1)


def test_the_ledger_and_participation_triggers_protect_history(
    api, enqueue, worker, migrator_engine, ledger
):
    me, _ch, pid, habit = setup(api)
    e = ev(me, habit, version=3)
    enqueue(e)
    worker.run_once()
    with migrator_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="older state version"):
            conn.execute(
                text(
                    "UPDATE challenge.progress_ledger SET state_version = 1 WHERE participation_id = :p"
                ),
                {"p": pid},
            )
        conn.rollback()
        for column, value in (
            ("habit_id", str(uuid.uuid4())),
            ("joined_at", "2020-01-01T00:00:00Z"),
        ):
            with pytest.raises(DBAPIError, match="immutable"):
                conn.execute(
                    text(f"UPDATE challenge.participations SET {column} = :v WHERE id = :p"),
                    {"v": value, "p": pid},
                )
            conn.rollback()
        with pytest.raises(DBAPIError, match="transition"):
            conn.execute(
                text(
                    "UPDATE challenge.participations SET status = 'LEFT', left_at = now() WHERE id = :p"
                ),
                {"p": pid},
            )
            conn.execute(
                text(
                    "UPDATE challenge.participations SET status = 'ACTIVE', left_at = NULL WHERE id = :p"
                ),
                {"p": pid},
            )
        conn.rollback()
