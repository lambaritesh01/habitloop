"""Validation, enrichment and normalisation into trusted Activity logs; ADR-016 timing rules; idempotency and recovery."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from hl_integration.normalizer import Crash, Processor, TransientError, WorkerRepository
from hl_integration.security import sign
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.integration
IB = "/api/integration/v1"
URL = f"{IB}/partners/habitloop-connect/events"
D5 = datetime(
    2026, 12, 5, 10, 0, tzinfo=UTC
)  # the habit's first day (Berlin 11:00); closes 2026-12-05T23:00Z
D6 = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)


def envelope(rows, raw_id):
    """The envelope the relay would publish for this raw event (taken from its real outbox row)."""
    b = rows("SELECT * FROM integration.outbox WHERE aggregate_id = :i ORDER BY id", i=raw_id)[0]
    return {"event_id": str(b["event_id"]), "type": b["event_type"], "version": b["schema_version"],
            "tenant_id": str(b["tenant_id"]), "correlation_id": b["correlation_id"],
            "occurred_at": b["occurred_at"].isoformat(), "data": b["payload"]}  # fmt: skip


def ingest(
    world, conn, value=30, unit="minutes", at=None, event_id=None, payload=None, headers=None
):
    """Sign and POST; returns the response. ``payload`` replaces the generated body."""
    sim = world.simulator(conn)
    body = json.dumps(
        payload or sim.event(value, unit, occurred_at=at or world.clock.now(), event_id=event_id),
        separators=(",", ":"),
    ).encode()
    ts = int(world.clock.now().timestamp())
    h = {
        "X-HL-Key-Id": conn["key_id"],
        "X-HL-Timestamp": str(ts),
        "X-HL-Signature": sign(conn["signing_secret"], ts, body),
        **(headers or {}),
    }
    return world.client.post(URL, content=body, headers=h)


def run(world, rows, conn, processor=None, **kw):
    r = ingest(world, conn, **kw)
    assert r.status_code == 202, r.text
    raw_id = r.json()["raw_event_id"]
    return raw_id, (processor or world.processor()).process(envelope(rows, raw_id))


def occ(rows, habit):
    return rows(
        "SELECT * FROM activity.occurrences WHERE habit_id = :h ORDER BY local_date", h=habit
    )


def logs(rows, habit):
    return rows(
        "SELECT * FROM activity.activity_logs WHERE habit_id = :h ORDER BY created_at", h=habit
    )


def events(rows, tenant, kind=None):
    """Occurrence events only (habit creation emits its own lifecycle events)."""
    where = " AND event_type = :k" if kind else " AND event_type LIKE 'activity.occurrence.%'"
    return rows(
        "SELECT * FROM activity.outbox WHERE tenant_id = :t" + where + " ORDER BY id",
        t=tenant,
        k=kind,
    )


def raw(rows, raw_id):
    return rows("SELECT * FROM integration.raw_events WHERE id = :i", i=raw_id)[0]


# ---- normalisation ------------------------------------------------------------------------------------------------
def test_a_valid_event_becomes_a_trusted_activity_log_and_completes_the_occurrence(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    r = ingest(
        world, conn, event_id="evt-complete-01", headers={"X-Correlation-ID": "corr-integration-1"}
    )
    raw_id = r.json()["raw_event_id"]
    out = world.processor().process(envelope(rows, raw_id))
    assert (out.kind, out.code, out.activity_status) == ("PROCESSED", "COMPLETED", "DONE")
    [log] = logs(rows, habit)
    assert (
        log["source"] == "INTEGRATION"
        and log["external_ref"] == "evt-complete-01"
        and float(log["value"]) == 30
    )
    assert log["ingested_at"] == D5 and log["event_time"] == D5
    assert occ(rows, habit)[0]["status"] == "DONE"
    [done] = events(rows, me.tenant_id, "activity.occurrence.completed")
    assert (
        done["payload"]["cause"] == "INTEGRATION_LOG"
        and done["correlation_id"] == "corr-integration-1"
    )
    row = raw(rows, raw_id)
    assert (
        row["status"] == "PROCESSED"
        and row["outcome_code"] == "COMPLETED"
        and row["activity_log_id"] == log["id"]
    )
    assert row["activity_status"] == "DONE" and row["processed_at"] is not None


def test_an_insufficient_event_records_partial_progress_without_completing(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    _, first = run(world, rows, conn, value=10)
    assert (first.code, first.activity_status) == ("PARTIAL", "OPEN")
    assert (
        float(occ(rows, habit)[0]["progress_value"]) == 10
        and events(rows, me.tenant_id, "activity.occurrence.completed") == []
    )
    _, second = run(world, rows, conn, value=20)
    assert (second.code, second.activity_status) == ("COMPLETED", "DONE")
    assert (
        len(logs(rows, habit)) == 2
        and len(events(rows, me.tenant_id, "activity.occurrence.completed")) == 1
    )


def test_done_never_regresses_and_extra_activity_adds_no_second_transition(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    run(world, rows, conn, value=30)
    _, extra = run(world, rows, conn, value=5)
    assert (extra.code, extra.activity_status) == ("ALREADY_DONE", "DONE")
    assert (
        occ(rows, habit)[0]["status"] == "DONE"
        and len(events(rows, me.tenant_id, "activity.occurrence.completed")) == 1
    )


@pytest.mark.parametrize(
    ("payload_edit", "code"),
    [
        ({"value": -5}, "VALUE_INVALID"),
        ({"value": 0}, "VALUE_INVALID"),
        ({"value": 2_000_000}, "VALUE_INVALID"),
        ({"value": "lots"}, "VALUE_INVALID"),
        ({"unit": "kilometres"}, "UNIT_MISMATCH"),
        ({"unit": ""}, "UNIT_INVALID"),
        ({"event_type": "sleep.recorded"}, "UNSUPPORTED_TYPE"),
        ({"occurred_at": "yesterday"}, "TIME_INVALID"),
        ({"occurred_at": "2026-12-05T10:00:00"}, "TIME_INVALID"),
        ({"occurred_at": "2026-12-05T10:03:00+00:00"}, "TIME_IN_FUTURE"),
        ({"tenant_id": "x"}, "SCHEMA_INVALID"),
    ],
)
def test_business_invalid_events_are_kept_as_evidence_and_rejected_not_dropped(
    world, rows, payload_edit, code
):
    me = world.person()
    conn, habit = world.mapped(me)
    sim = world.simulator(conn)
    payload = {
        **sim.event(30, "minutes", occurred_at=D5, event_id=f"evt-bad-{uuid.uuid4().hex[:8]}"),
        **payload_edit,
    }
    raw_id, out = run(world, rows, conn, payload=payload)
    assert (out.kind, out.code) == ("REJECTED", code)
    row = raw(rows, raw_id)
    assert (
        row["status"] == "REJECTED"
        and row["outcome_code"] == code
        and row["activity_log_id"] is None
    )
    assert row["payload"] is not None and row["processed_at"] == D5
    assert logs(rows, habit) == [] and events(rows, me.tenant_id) == []


def test_a_missing_value_is_rejected_as_invalid(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    payload = {
        "event_id": "evt-novalue-01",
        "event_type": "activity.recorded",
        "unit": "minutes",
        "occurred_at": D5.isoformat(),
    }
    _, out = run(world, rows, conn, payload=payload)
    assert (out.kind, out.code) == ("REJECTED", "VALUE_INVALID")


def test_event_time_selects_the_occurrence_and_the_schedule_version_in_force(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    versions_before = rows(
        "SELECT id FROM activity.habit_schedule_versions WHERE habit_id = :h", h=habit
    )
    world.clock.set(D6)
    _, out = run(
        world, rows, conn, value=30, at=datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    )  # Berlin 10:00 on 6 Dec
    assert out.code == "COMPLETED"
    days = {str(o["local_date"]): o for o in occ(rows, habit)}
    assert days["2026-12-06"]["status"] == "DONE" and days["2026-12-05"]["status"] == "OPEN"
    assert logs(rows, habit)[0]["occurrence_id"] == days["2026-12-06"]["id"]
    assert days["2026-12-06"]["schedule_version_id"] == versions_before[0]["id"]
    assert (
        rows("SELECT id FROM activity.habit_schedule_versions WHERE habit_id = :h", h=habit)
        == versions_before
    )  # history untouched


def test_an_eligible_late_correction_changes_missed_to_done(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    world.clock.set(
        D6
    )  # the 5 Dec occurrence closed at 23:00Z yesterday; the correction window is open until 23:00Z today
    _, out = run(world, rows, conn, value=30, at=D5)
    assert (out.code, out.activity_status) == ("CORRECTED", "DONE")
    first = occ(rows, habit)[0]
    assert first["status"] == "DONE" and first["late"] is True
    assert [e["event_type"] for e in events(rows, me.tenant_id)] == [
        "activity.occurrence.missed",
        "activity.occurrence.corrected",
    ]


def test_a_submission_beyond_the_correction_deadline_is_rejected_and_changes_nothing(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    world.clock.set(datetime(2026, 12, 7, 0, 0, tzinfo=UTC))  # 1 h after the 24 h deadline of 5 Dec
    raw_id, out = run(world, rows, conn, value=30, at=D5)
    assert (out.kind, out.code) == ("REJECTED", "CORRECTION_WINDOW_CLOSED")
    assert (
        logs(rows, habit) == []
        and occ(rows, habit)[0]["status"] == "OPEN"
        and events(rows, me.tenant_id) == []
    )
    assert raw(rows, raw_id)["status"] == "REJECTED"


def test_the_original_ingestion_time_not_the_processing_time_enforces_the_deadline(world, rows):
    me, other = world.person(), world.person()
    conn, habit = world.mapped(me)
    conn2, _ = world.mapped(other)  # both habits start on 5 Dec
    world.clock.set(datetime(2026, 12, 6, 22, 0, tzinfo=UTC))  # one hour BEFORE the deadline
    r = ingest(world, conn, value=30, at=D5)
    raw_id = r.json()["raw_event_id"]
    world.clock.set(
        datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    )  # processed two days later, long after the deadline
    out = world.processor().process(envelope(rows, raw_id))
    assert (out.kind, out.code) == ("PROCESSED", "CORRECTED")
    assert logs(rows, habit)[0]["ingested_at"] == datetime(2026, 12, 6, 22, 0, tzinfo=UTC)
    # the contrast: the same event ingested after the deadline is refused even if processed immediately
    _, late = run(world, rows, conn2, value=30, at=D5)
    assert late.code == "CORRECTION_WINDOW_CLOSED"


# ---- idempotency, concurrency and recovery ----------------------------------------------------------------------------
def test_repeated_processing_cannot_add_a_second_log_or_transition(world, rows, migrator_engine):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id, _first = run(world, rows, conn, value=30)
    env = envelope(rows, raw_id)
    assert world.processor().process(env).kind == "DUPLICATE"
    with (
        migrator_engine.begin() as c
    ):  # force the Activity-level idempotency path: forget the outcome
        c.execute(
            text(
                "UPDATE integration.raw_events SET status = 'RECEIVED', processed_at = NULL, outcome_code = NULL WHERE id = :i"
            ),
            {"i": raw_id},
        )
    again = world.processor().process(env)
    assert (again.kind, again.code) == ("PROCESSED", "DUPLICATE_LOG")
    assert (
        len(logs(rows, habit)) == 1
        and len(events(rows, me.tenant_id, "activity.occurrence.completed")) == 1
    )


def test_concurrent_processing_of_one_event_creates_one_log(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    r = ingest(world, conn, value=30)
    env = envelope(rows, r.json()["raw_event_id"])
    with ThreadPoolExecutor(6) as pool:
        outcomes = list(pool.map(lambda _: world.processor().process(env).kind, range(6)))
    assert set(outcomes) <= {"PROCESSED", "DUPLICATE"} and "PROCESSED" in outcomes
    assert (
        len(logs(rows, habit)) == 1
        and len(events(rows, me.tenant_id, "activity.occurrence.completed")) == 1
    )


def test_a_crash_after_the_activity_commit_is_recovered_without_duplicate_credit(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    r = ingest(world, conn, value=30)
    raw_id = r.json()["raw_event_id"]
    env = envelope(rows, raw_id)

    def crash() -> None:
        raise Crash

    with pytest.raises(Crash):
        world.processor(after_activity=crash).process(env)
    assert (
        len(logs(rows, habit)) == 1 and raw(rows, raw_id)["status"] == "RECEIVED"
    )  # Activity committed, Integration did not know
    out = world.processor().process(env)
    assert (out.kind, out.code) == ("PROCESSED", "DUPLICATE_LOG")
    assert (
        raw(rows, raw_id)["status"] == "PROCESSED"
        and raw(rows, raw_id)["activity_log_id"] == logs(rows, habit)[0]["id"]
    )
    assert (
        len(logs(rows, habit)) == 1
        and len(events(rows, me.tenant_id, "activity.occurrence.completed")) == 1
    )


# ---- envelope trust ----------------------------------------------------------------------------------------------------
def test_the_envelope_is_only_a_pointer_the_trusted_record_decides(world, rows):
    me, other = world.person(), world.person()
    conn, habit = world.mapped(me)
    raw_id = ingest(world, conn, value=30).json()["raw_event_id"]
    env = envelope(rows, raw_id)
    forged = {**env, "data": {**env["data"], "user_id": other.user_id}}
    out = world.processor().process(forged)
    assert (out.kind, out.code) == ("REJECTED", "ENVELOPE_MISMATCH") and logs(rows, habit) == []
    assert (
        world.processor().process({**env, "tenant_id": other.tenant_id}).kind == "DUPLICATE"
    )  # already rejected: first outcome wins


@pytest.mark.parametrize(
    "edit",
    [
        {"type": "integration.event.other"},
        {"version": 2},
        {"data": {"raw_event_id": "nope"}},
        {"data": None},
    ],
)
def test_unusable_envelopes_are_consumed_without_retry(world, rows, edit):
    me = world.person()
    conn, _ = world.mapped(me)
    raw_id = ingest(world, conn, value=30).json()["raw_event_id"]
    out = world.processor().process({**envelope(rows, raw_id), **edit})
    assert out.kind == "INVALID_ENVELOPE" and raw(rows, raw_id)["status"] == "RECEIVED"


def test_an_unknown_raw_event_is_an_invalid_envelope(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    raw_id = ingest(world, conn, value=30).json()["raw_event_id"]
    env = envelope(rows, raw_id)
    env["data"] = {**env["data"], "raw_event_id": str(uuid.uuid4())}
    assert world.processor().process(env).code == "UNKNOWN_RAW_EVENT"


def test_a_connection_revoked_after_ingestion_rejects_the_pending_event(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = ingest(world, conn, value=30).json()["raw_event_id"]
    assert (
        world.client.post(f"{IB}/connections/{conn['id']}/disconnect", headers=me.auth).status_code
        == 200
    )
    out = world.processor().process(envelope(rows, raw_id))
    assert (out.kind, out.code) == ("REJECTED", "CONNECTION_REVOKED") and logs(rows, habit) == []


# ---- transient failures, dead letters and replay -----------------------------------------------------------------------------
class FlakyRepo(WorkerRepository):
    def __init__(self, db) -> None:
        super().__init__(db)
        self.broken = True

    def apply_activity_log(self, ev, event, correlation):
        if self.broken:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return super().apply_activity_log(ev, event, correlation)


def test_transient_failures_are_bounded_then_dead_lettered_and_an_operator_can_replay(world, rows):
    me = world.person()
    conn, habit = world.mapped(me)
    raw_id = ingest(world, conn, value=30).json()["raw_event_id"]
    env = envelope(rows, raw_id)
    repo = FlakyRepo(world.db("worker", "integration.raw_events"))
    proc = Processor(repo, world.clock, max_attempts=3)
    for attempt in (1, 2):
        with pytest.raises(TransientError):
            proc.process(env)
        r = raw(rows, raw_id)
        assert (r["status"], r["attempts"]) == ("RETRY", attempt) and "OperationalError" in r[
            "last_error"
        ]
    dead = proc.process(
        env
    )  # the third failure exhausts the budget: consumed, no further delivery retries
    assert (dead.kind, dead.code) == ("DEAD", "RETRIES_EXHAUSTED") and raw(rows, raw_id)[
        "status"
    ] == "DEAD"
    assert logs(rows, habit) == []
    with world.db(
        "worker", "integration.raw_events"
    ).system() as c:  # operator replay (worker role only)
        assert (
            c.execute(
                text("SELECT integration.worker_replay(:i, :now)"),
                {"i": raw_id, "now": world.clock.now()},
            ).scalar_one()
            is True
        )
    assert (
        raw(rows, raw_id)["status"] == "RECEIVED"
        and len(rows("SELECT 1 FROM integration.outbox WHERE aggregate_id = :i", i=raw_id)) == 2
    )
    repo.broken = False
    ok = proc.process(env)
    assert (ok.kind, ok.code) == ("PROCESSED", "COMPLETED") and len(logs(rows, habit)) == 1


def test_replay_ignores_events_that_are_not_failed(world, rows):
    me = world.person()
    conn, _ = world.mapped(me)
    raw_id, _ = run(world, rows, conn, value=30)
    with world.db("worker", "integration.raw_events").system() as c:
        assert (
            c.execute(
                text("SELECT integration.worker_replay(:i, :now)"),
                {"i": raw_id, "now": world.clock.now()},
            ).scalar_one()
            is False
        )
    assert len(rows("SELECT 1 FROM integration.outbox WHERE aggregate_id = :i", i=raw_id)) == 1
