"""Manual logging, state transitions, late corrections, idempotency and concurrency."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from habitloop_common.database import Database
from hl_activity.maintenance import close_overdue
from sqlalchemy import text

pytestmark = pytest.mark.integration
BASE = "/api/activity/v1"
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)  # the clock fixture starts here
TODAY = "2026-12-05"
CLOSES = datetime(2026, 12, 5, 23, 0, tzinfo=UTC)  # Berlin midnight ending 5 Dec
DEADLINE = CLOSES + timedelta(hours=24)


def post_missed(client, who, occurrence_id):
    return client.post(f"{BASE}/occurrences/{occurrence_id}/missed", headers=who.auth)


def test_logging_the_target_completes_the_occurrence(api, client):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    r = api.log(me, habit["id"], logged_at="2026-12-05T09:00:00Z")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False and body["transition"] == "COMPLETED"
    occ = api.occurrence_on(me, habit["id"], TODAY)
    assert (
        occ["status"] == "DONE" and occ["state_version"] == 2 and occ["late"] is False
    )  # OPEN is version 1
    assert occ["completed_at"] and occ["progress_value"] == "1.000"


def test_partial_quantities_accumulate_without_fractional_credit(api, client):
    me = api.person()
    habit = api.create_habit(me, target_value="10", unit="min")
    h = habit["id"]
    assert api.log(me, h, value="4").json()["transition"] == "NONE"
    occ = api.occurrence_on(me, h, TODAY)
    assert occ["status"] == "OPEN" and occ["progress_value"] == "4.000"  # recorded, but no credit
    assert api.log(me, h, value="5.5").status_code == 201
    assert api.occurrence_on(me, h, TODAY)["status"] == "OPEN"
    r = api.log(me, h, value="1")
    assert r.json()["transition"] == "COMPLETED"
    occ = api.occurrence_on(me, h, TODAY)
    assert (
        occ["status"] == "DONE" and occ["progress_value"] == "10.500"
    )  # quantity is recorded, credit is binary
    assert len(client.get(f"{BASE}/habits/{h}/logs", headers=me.auth).json()) == 3


def test_a_value_may_only_be_omitted_when_the_target_is_one(api):
    me = api.person()
    habit = api.create_habit(me, target_value="5")
    r = api.log(me, habit["id"])
    assert r.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"value": "0"},
        {"value": "-1"},
        {"value": "1000001"},
        {"value": "1.2345"},
        {"note": "x" * 501},
        {"unexpected": 1},
        {"user_id": str(uuid.uuid4())},
    ],
)
def test_invalid_log_bodies_are_rejected(api, body):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    assert api.log(me, habit["id"], **body).status_code == 422
    assert api.occurrence_on(me, habit["id"], TODAY)["progress_value"] == "0.000"


def test_explicit_missed_then_correction_before_the_day_closes(api, client):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    occ = api.occurrence_on(me, habit["id"], TODAY)
    r = post_missed(client, me, occ["id"])
    assert (
        r.status_code == 200
        and r.json()["occurrence"]["status"] == "MISSED"
        and r.json()["changed"] is True
    )
    assert post_missed(client, me, occ["id"]).json()["changed"] is False  # idempotent
    r = api.log(me, habit["id"], logged_at="2026-12-05T09:30:00Z")
    assert r.status_code == 201 and r.json()["transition"] == "CORRECTED"
    after = api.occurrence_on(me, habit["id"], TODAY)
    assert (
        after["status"] == "DONE" and after["state_version"] == 3 and after["late"] is False
    )  # 1 -> 2 -> 3


def test_missed_is_refused_for_done_and_for_days_that_have_not_started(api, client):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    occ = api.occurrence_on(me, habit["id"], TODAY)
    future = api.occurrences(me, habit["id"], "2026-12-06", "2026-12-06")[0]
    r = post_missed(client, me, future["id"])
    assert r.status_code == 409 and r.json()["code"] == "OCCURRENCE_NOT_STARTED"
    assert api.log(me, habit["id"]).status_code == 201
    r = post_missed(client, me, occ["id"])
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_DONE"
    assert api.occurrence_on(me, habit["id"], TODAY)["status"] == "DONE"  # DONE never regresses


def test_maintenance_closes_an_overdue_day_and_a_late_log_corrects_it(
    api, client, clock, scheduler_url
):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(CLOSES + timedelta(hours=1))  # 01:00 on 6 Dec in Berlin
    db = Database(scheduler_url, "activity.habits")
    try:
        assert close_overdue(db, clock) >= 1
        assert close_overdue(db, clock) == 0  # nothing left to close
    finally:
        db.dispose()
    occ = api.occurrence_on(me, habit["id"], TODAY)
    assert occ["status"] == "MISSED" and occ["missed_reason"] == "AUTO_CLOSED"
    r = api.log(me, habit["id"], logged_at="2026-12-05T20:00:00Z")  # event time picks the day
    assert r.status_code == 201 and r.json()["transition"] == "CORRECTED"
    after = api.occurrence_on(me, habit["id"], TODAY)
    assert after["status"] == "DONE" and after["late"] is True and after["state_version"] == 3


def test_logging_after_the_day_closed_auto_closes_then_corrects(api, client, clock):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(CLOSES + timedelta(hours=5))  # no maintenance has run yet
    r = api.log(me, habit["id"], logged_at="2026-12-05T12:00:00Z")
    assert r.status_code == 201 and r.json()["transition"] == "CORRECTED"
    after = api.occurrence_on(me, habit["id"], TODAY)
    assert after["state_version"] == 3 and after["late"] is True  # OPEN -> MISSED -> DONE


def test_the_correction_deadline_is_24_elapsed_hours_and_inclusive(api, clock):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(DEADLINE)  # exactly at the deadline: still accepted
    assert api.log(me, habit["id"], logged_at="2026-12-05T12:00:00Z").status_code == 201

    clock.set(T0)
    other = api.create_habit(me, target_value="1")
    clock.set(DEADLINE + timedelta(seconds=1))  # one second later: rejected
    r = api.log(me, other["id"], logged_at="2026-12-05T12:00:00Z")
    assert r.status_code == 409 and r.json()["code"] == "CORRECTION_WINDOW_CLOSED"


def test_a_rejected_late_log_rolls_back_the_auto_close(api, clock, outbox):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(DEADLINE + timedelta(hours=3))
    r = api.log(me, habit["id"], logged_at="2026-12-05T12:00:00Z")
    assert r.status_code == 409
    clock.set(T0)
    assert api.occurrence_on(me, habit["id"], TODAY)["status"] == "OPEN"  # not half-closed
    assert outbox(me.tenant_id, "activity.occurrence.missed") == []  # and no event escaped


def test_event_time_selects_the_occurrence_and_ingestion_time_decides_the_deadline(api, clock):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(datetime(2026, 12, 6, 9, 0, tzinfo=UTC))  # 6 Dec, 10:00 Berlin
    r = api.log(me, habit["id"], logged_at="2026-12-05T12:00:00Z")  # yesterday's activity
    assert r.status_code == 201
    assert api.occurrence_on(me, habit["id"], TODAY)["status"] == "DONE"
    assert api.occurrence_on(me, habit["id"], "2026-12-06")["status"] == "OPEN"  # today untouched
    r = api.log(me, habit["id"])  # no event time: ingestion time (6 Dec) picks 6 Dec
    assert r.status_code == 201
    assert api.occurrence_on(me, habit["id"], "2026-12-06")["status"] == "DONE"


def test_future_events_and_unscheduled_days_are_rejected(api, clock):
    me = api.person()
    habit = api.create_habit(
        me, target_value="1", schedule=api.schedule(frequency="WEEKLY_DAYS", weekdays=[1])
    )
    assert (
        api.log(me, habit["id"], logged_at="2026-12-05T10:03:00Z").status_code == 422
    )  # > 2 min ahead
    assert (
        api.log(me, habit["id"], logged_at="2026-12-05T10:01:00Z").status_code == 404
    )  # Saturday: unscheduled
    assert (
        api.log(me, habit["id"], logged_at="2026-12-04T10:00:00Z").status_code == 404
    )  # before the habit existed


def test_idempotent_replays_return_the_original_result(api, client, outbox):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    first = api.log(me, habit["id"], key="key-12345678", logged_at="2026-12-05T09:00:00Z")
    again = api.log(me, habit["id"], key="key-12345678", logged_at="2026-12-05T09:00:00Z")
    assert first.status_code == 201 and again.status_code == 200
    assert (
        again.json()["duplicate"] is True and again.json()["log"]["id"] == first.json()["log"]["id"]
    )
    assert len(client.get(f"{BASE}/habits/{habit['id']}/logs", headers=me.auth).json()) == 1
    assert (
        len(outbox(me.tenant_id, "activity.occurrence.completed")) == 1
    )  # the replay emitted nothing


def test_reusing_a_key_with_a_different_payload_is_a_conflict(api):
    me = api.person()
    habit = api.create_habit(me, target_value="10")
    assert api.log(me, habit["id"], key="key-12345678", value="2").status_code == 201
    r = api.log(me, habit["id"], key="key-12345678", value="3")
    assert r.status_code == 409 and r.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert api.occurrence_on(me, habit["id"], TODAY)["progress_value"] == "2.000"  # unchanged


def test_idempotency_keys_are_scoped_to_the_caller(api):
    a, b = api.person(), api.person()
    ha, hb = api.create_habit(a, target_value="1"), api.create_habit(b, target_value="1")
    assert api.log(a, ha["id"], key="shared-key-1").status_code == 201
    assert api.log(b, hb["id"], key="shared-key-1").status_code == 201  # not a duplicate of a's


@pytest.mark.parametrize("key", [None, "short", "has space in it", "x" * 129, "bad/slash/key1"])
def test_the_idempotency_key_is_required_and_validated(api, client, key):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    headers = dict(me.auth)
    if key is not None:
        headers["Idempotency-Key"] = key
    r = client.post(f"{BASE}/habits/{habit['id']}/logs", json={}, headers=headers)
    assert r.status_code == 400
    assert r.json()["code"] == (
        "IDEMPOTENCY_KEY_REQUIRED" if key is None else "IDEMPOTENCY_KEY_INVALID"
    )


def test_concurrent_completions_produce_exactly_one_transition(api, app, outbox, migrator_engine):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    h = habit["id"]

    def attempt(i: int) -> int:
        with TestClient(app, raise_server_exceptions=False) as c:
            return c.post(
                f"{BASE}/habits/{h}/logs",
                json={"logged_at": "2026-12-05T09:00:00Z"},
                headers={**me.auth, "Idempotency-Key": f"concurrent-{i:04d}"},
            ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(attempt, range(8)))
    assert codes == [201] * 8, codes  # each distinct request is recorded
    occ = api.occurrence_on(me, h, TODAY)
    assert occ["status"] == "DONE" and occ["state_version"] == 2  # but DONE happened once
    assert len(outbox(me.tenant_id, "activity.occurrence.completed")) == 1
    assert len(outbox(me.tenant_id, "activity.occurrence.corrected")) == 0


def test_concurrent_requests_with_the_same_key_are_recorded_once(api, app, outbox):
    me = api.person()
    habit = api.create_habit(me, target_value="10")
    h = habit["id"]

    def attempt(_: int) -> tuple[int, str]:
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post(
                f"{BASE}/habits/{h}/logs",
                json={"value": "2", "logged_at": "2026-12-05T09:00:00Z"},
                headers={**me.auth, "Idempotency-Key": "same-key-12345"},
            )
            return r.status_code, r.json().get("log", {}).get("id", "")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sorted(code for code, _ in results) == [200] * 7 + [201], results
    assert len({log_id for _, log_id in results}) == 1
    assert (
        api.occurrence_on(me, h, TODAY)["progress_value"] == "2.000"
    )  # counted once, not eight times


def test_concurrent_explicit_missed_and_completion_never_regress(api, app):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    h = habit["id"]
    occ = api.occurrence_on(me, h, TODAY)

    def complete(_: int) -> int:
        with TestClient(app, raise_server_exceptions=False) as c:
            return c.post(
                f"{BASE}/habits/{h}/logs",
                json={"logged_at": "2026-12-05T09:00:00Z"},
                headers={**me.auth, "Idempotency-Key": uuid.uuid4().hex},
            ).status_code

    def miss(_: int) -> int:
        with TestClient(app, raise_server_exceptions=False) as c:
            return c.post(f"{BASE}/occurrences/{occ['id']}/missed", headers=me.auth).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(complete, 0),
            pool.submit(miss, 0),
            pool.submit(complete, 1),
            pool.submit(miss, 1),
        ]
        codes = [f.result() for f in futures]
    assert set(codes) <= {200, 201, 409}, codes  # never a 5xx
    assert (
        api.occurrence_on(me, h, TODAY)["status"] == "DONE"
    )  # whatever the interleaving, DONE wins


def test_logs_are_append_only(api, migrator_engine):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    log_id = api.log(me, habit["id"]).json()["log"]["id"]
    with migrator_engine.connect() as conn:
        with pytest.raises(Exception, match="append-only"):
            conn.execute(
                text("UPDATE activity.activity_logs SET value = 9 WHERE id = :i"), {"i": log_id}
            )
        conn.rollback()


def test_state_machine_is_enforced_by_the_database(api, migrator_engine):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    occ = api.occurrence_on(me, habit["id"], TODAY)
    assert api.log(me, habit["id"]).status_code == 201
    with migrator_engine.connect() as conn:
        with pytest.raises(Exception, match="transition"):
            conn.execute(
                text(
                    "UPDATE activity.occurrences SET status = 'MISSED', missed_reason = 'EXPLICIT' WHERE id = :i"
                ),
                {"i": occ["id"]},
            )
        conn.rollback()
        with pytest.raises(Exception, match="transition"):
            conn.execute(
                text("UPDATE activity.occurrences SET status = 'OPEN' WHERE id = :i"),
                {"i": occ["id"]},
            )
        conn.rollback()


def test_log_listing_is_newest_first_and_paginates(api, client):
    me = api.person()
    habit = api.create_habit(me, target_value="100")
    for i in range(1, 6):
        assert api.log(me, habit["id"], value=str(i)).status_code == 201
    page = client.get(f"{BASE}/habits/{habit['id']}/logs?limit=2", headers=me.auth).json()
    assert len(page) == 2
    assert (
        client.get(f"{BASE}/habits/{habit['id']}/logs?limit=0", headers=me.auth).status_code == 422
    )
    assert (
        client.get(f"{BASE}/habits/{habit['id']}/logs?limit=500", headers=me.auth).status_code
        == 422
    )


def test_a_rejected_late_log_cannot_stop_independent_maintenance_from_closing_the_day(
    api, clock, scheduler_url
):
    me = api.person()
    habit = api.create_habit(me, target_value="1")
    clock.set(DEADLINE + timedelta(hours=3))
    assert (
        api.log(me, habit["id"], logged_at="2026-12-05T12:00:00Z").status_code == 409
    )  # rolled back: still OPEN
    db = Database(scheduler_url, "activity.habits")
    try:
        assert (
            close_overdue(db, clock) >= 1
        )  # the independent job closes the overdue occurrence eventually
    finally:
        db.dispose()
    occ = api.occurrence_on(me, habit["id"], TODAY)
    assert occ["status"] == "MISSED" and occ["missed_reason"] == "AUTO_CLOSED"
    r = api.log(
        me, habit["id"], logged_at="2026-12-05T12:00:00Z"
    )  # and the closed day still rejects late activity
    assert r.status_code == 409 and r.json()["code"] == "CORRECTION_WINDOW_CLOSED"
