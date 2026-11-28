"""Projection into DynamoDB (real SDK calls against the local emulator): keys, idempotency, versions, concurrency, recovery."""

from __future__ import annotations

import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest
from hl_analytics.projector import Projector
from hl_analytics.store import Store, user_pk
from hl_analytics.testkit import (
    NOW,
    Ids,
    challenge_created,
    envelope,
    habit_created,
    occurrence,
    participation,
    schedule_version,
)

pytestmark = pytest.mark.integration


def D(n: int) -> date:  # n days before the local "today" (9 Dec 2026)
    return date(2026, 12, 9) - timedelta(days=n)


def hs(store: Store, ids: Ids) -> dict:
    item = store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")
    assert item is not None
    return item


def strip(item: dict) -> dict:
    return {
        k: v
        for k, v in item.items()
        if k not in ("updated_at", "rev", "event_id", "claimed_at", "finished_at", "ttl")
    }


def seed(projector: Projector, ids: Ids, plan: list[tuple[int, str]]) -> None:
    projector.apply(habit_created(ids))
    projector.apply(schedule_version(ids))
    for back, status in plan:
        projector.apply(occurrence(ids, D(back), status))


# ---- keys and access patterns ------------------------------------------------------------------------------------------------------
def test_items_are_stored_under_the_documented_keys_and_never_scanned(projector, store, ddb, ids):
    seed(projector, ids, [(2, "DONE"), (1, "MISSED")])
    pk = user_pk(ids.tenant, ids.user)
    sks = {i["SK"] for i in store.query(pk)}
    assert {
        f"H#{ids.habit}#D#{D(2)}",
        f"H#{ids.habit}#D#{D(1)}",
        f"HM#{ids.habit}",
        f"HV#{ids.habit}#0001",
        f"HS#{ids.habit}",
        "DASH",
    } <= sks
    cohort = {i["SK"] for i in store.query(f"T#{ids.tenant}#COHORT")}
    assert f"M#{ids.user}" in cohort and f"W#2026-W50#U#{ids.user}" in cohort
    assert store.get(f"EVT#{uuid.uuid4()}", "C#analytics") is None
    assert not {"scan"} & set(ddb.calls) and {"get_item", "put_item", "query"} <= set(ddb.calls)


def test_the_summary_carries_the_approved_metrics(projector, store, ids):
    seed(projector, ids, [(3, "DONE"), (2, "DONE"), (1, "MISSED")])
    s = hs(store, ids)
    assert s["completion_rate"] == 0.6667 and s["totals"] == {
        "closed": 3,
        "done": 2,
        "missed": 1,
        "rate": 0.6667,
    }
    assert s["consistency_score"] == pytest.approx(66.67, abs=0.01)
    assert s["streak"]["current"] == 0 and s["streak"]["longest"] == 2
    assert (
        s["as_of_date"] == "2026-12-09"
        and s["timezone"] == "Europe/Berlin"
        and s["current_schedule_version_id"] == ids.version
    )
    assert [w["iso_week"] for w in s["trend"]][-1] == "2026-W50" and len(s["trend"]) == 8
    assert s["trend"][0].get("rate") is None  # a gap stays absent/null, never zero


def test_no_closed_occurrences_gives_null_rates(projector, store, ids):
    projector.apply(habit_created(ids))
    projector.apply(schedule_version(ids))
    s = hs(store, ids)
    assert (
        s.get("completion_rate") is None
        and s.get("consistency_score") is None
        and s["totals"]["closed"] == 0
    )


# ---- idempotency, conflicts, ordering -------------------------------------------------------------------------------------------------
def test_an_identical_duplicate_is_recognised_and_changes_nothing(projector, store, ids):
    e = occurrence(ids, D(1))
    assert projector.apply(e).kind == "APPLIED"
    before = store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")
    again = projector.apply(e)
    assert again.kind == "DUPLICATE"
    assert (
        store.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}") == before
    )  # not even the revision moved


def test_the_same_event_id_with_a_different_payload_is_a_conflict_and_is_not_applied(
    projector, store, ids
):
    first = occurrence(ids, D(1), "DONE", event_id="11111111-1111-4111-8111-111111111111")
    assert projector.apply(first).kind == "APPLIED"
    forged = occurrence(
        ids, D(1), "MISSED", version=3, event_id="11111111-1111-4111-8111-111111111111"
    )
    assert projector.apply(forged).kind == "CONFLICT"
    assert store.get(user_pk(ids.tenant, ids.user), f"H#{ids.habit}#D#{D(1)}")["status"] == "DONE"


def test_an_older_version_never_overwrites_a_newer_one(projector, store, ids):
    assert projector.apply(occurrence(ids, D(1), "DONE", version=3)).kind == "APPLIED"
    stale = projector.apply(occurrence(ids, D(1), "MISSED", version=2))
    assert stale.kind == "STALE"
    fact = store.get(user_pk(ids.tenant, ids.user), f"H#{ids.habit}#D#{D(1)}")
    assert fact["status"] == "DONE" and fact["state_version"] == 3


def test_two_different_states_with_one_version_are_a_conflict(projector, store, ids):
    projector.apply(occurrence(ids, D(1), "DONE", version=2))
    other = occurrence(ids, D(1), "MISSED", version=2)
    assert projector.apply(other).kind == "CONFLICT"
    marker = store.get(f"EVT#{other['event_id']}", "C#analytics")
    assert marker["status"] == "CONFLICT"


def test_a_late_correction_missed_to_done_updates_every_derived_value(projector, store, ids):
    seed(projector, ids, [(3, "DONE"), (2, "MISSED"), (1, "DONE")])
    assert hs(store, ids)["streak"]["current"] == 1 and hs(store, ids)["completion_rate"] == 0.6667
    assert projector.apply(occurrence(ids, D(2), "DONE", version=3, late=True)).kind == "APPLIED"
    s = hs(store, ids)
    assert (s["streak"]["current"], s["completion_rate"], s["totals"]["missed"]) == (3, 1.0, 0)
    week = store.get(f"T#{ids.tenant}#COHORT", f"W#2026-W50#U#{ids.user}")
    assert (
        week["rate"] == 1.0 and week["done"] == 2
    )  # W50 holds 7-8 Dec; the cohort user-week was recomputed too (never incremented)


def test_replays_in_any_order_converge_to_the_same_projection(
    projector, store, ids, clock, metrics, table_name, ddb
):
    events = [
        occurrence(ids, D(i), "MISSED" if i % 3 == 0 else "DONE", version=2 + (i % 2))
        for i in range(1, 9)
    ]
    for e in events:
        projector.apply(e)
    expected = strip(hs(store, ids))
    other = Store(ddb, table_name + "-b")
    other.ensure_table()
    p2 = Projector(other, clock, metrics)
    for e in reversed(events + events[:3]):  # reversed, with duplicates
        p2.apply(e)
    assert strip(other.get(user_pk(ids.tenant, ids.user), f"HS#{ids.habit}")) == expected


# ---- partial failures, crashes and restarts --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("crash_at", ["after_fact", "after_summary", "after_cohort", "before_ack"])
def test_a_crash_between_projection_steps_is_repaired_by_redelivery(
    store, clock, metrics, ids, crash_at
):
    seed(Projector(store, clock, metrics), ids, [(3, "DONE"), (2, "DONE")])
    e = occurrence(ids, D(1), "DONE")

    def boom(step: str) -> None:
        if step == crash_at:
            raise RuntimeError("process died")

    with pytest.raises(RuntimeError):
        Projector(store, clock, metrics, after_step=boom).apply(e)
    assert (
        store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "IN_PROGRESS"
    )  # the acknowledgement was NOT written
    restarted = Projector(store, clock, metrics)  # a new process
    assert restarted.apply(e).kind in ("APPLIED", "STALE")
    assert store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "DONE"
    s = hs(store, ids)
    assert s["totals"]["closed"] == 3 and s["streak"]["current"] == 3
    assert (
        store.get(f"T#{ids.tenant}#COHORT", f"W#2026-W50#U#{ids.user}")["done"] == 2
    )  # W50 holds only 7 and 8 Dec (6 Dec is W49)
    assert Projector(store, clock, metrics).apply(e).kind == "DUPLICATE"


def test_a_dynamodb_outage_during_fan_out_leaves_the_event_unacknowledged_and_recoverable(
    ddb, table_name, clock, metrics, ids
):
    failing = {"on": True}

    def outage(op: str) -> None:
        if failing["on"] and op == "dash":
            raise ConnectionError("DynamoDB unavailable")

    store = Store(ddb, table_name)
    store.ensure_table()
    flaky = Projector(Store(ddb, table_name, fault=outage), clock, metrics)
    e = occurrence(ids, D(1))
    with pytest.raises(ConnectionError):
        flaky.apply(e)
    assert store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "IN_PROGRESS"
    failing["on"] = False
    assert flaky.apply(e).kind in ("APPLIED", "STALE")
    assert (
        store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "DONE"
        and hs(store, ids)["totals"]["closed"] == 1
    )


def test_the_projection_persists_across_consumer_restarts(ddb, table_name, clock, metrics, ids):
    s1 = Store(ddb, table_name)
    s1.ensure_table()
    seed(Projector(s1, clock, metrics), ids, [(2, "DONE"), (1, "DONE")])
    del s1  # "restart": a brand-new client/store/projector sees the same durable state
    s2 = Store(ddb, table_name)
    assert hs(s2, ids)["streak"]["current"] == 2
    assert Projector(s2, clock, metrics).apply(occurrence(ids, D(0), "DONE")).kind == "APPLIED"
    assert hs(s2, ids)["streak"]["current"] == 3


# ---- concurrency -----------------------------------------------------------------------------------------------------------------------
def test_concurrent_updates_to_one_habit_never_lose_an_update(store, clock, metrics, ids):
    seed(Projector(store, clock, metrics), ids, [])
    events = [occurrence(ids, D(i), "DONE" if i % 4 else "MISSED") for i in range(1, 17)]
    with ThreadPoolExecutor(8) as pool:
        kinds = list(pool.map(lambda e: Projector(store, clock, metrics).apply(e).kind, events))
    assert set(kinds) == {"APPLIED"}
    s = hs(store, ids)
    assert s["totals"]["closed"] == 16 and s["totals"]["missed"] == 4 and s["facts"] == 16
    assert len(store.query(user_pk(ids.tenant, ids.user), prefix=f"H#{ids.habit}#D#")) == 16


def test_concurrent_delivery_of_the_same_event_applies_it_once(store, clock, metrics, ids):
    e = occurrence(ids, D(1))
    with ThreadPoolExecutor(8) as pool:
        kinds = list(pool.map(lambda _: Projector(store, clock, metrics).apply(e).kind, range(8)))
    assert set(kinds) <= {"APPLIED", "STALE", "DUPLICATE"} and "APPLIED" in kinds
    assert hs(store, ids)["totals"]["closed"] == 1
    assert store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "DONE"


# ---- schedule history ------------------------------------------------------------------------------------------------------------------
def test_schedule_versions_may_arrive_in_any_order_and_superseded_ones_are_never_current(
    projector, store, ids
):
    v2 = str(uuid.uuid4())
    pending = str(uuid.uuid4())
    # the superseding version (2) arrives BEFORE the version it supersedes (1)
    projector.apply(
        schedule_version(
            ids,
            2,
            tz="Asia/Tokyo",
            effective=datetime(2026, 12, 1, tzinfo=UTC),
            version_id=v2,
            superseded=[pending],
        )
    )
    projector.apply(
        schedule_version(ids, 1, version_id=pending, effective=datetime(2026, 12, 1, tzinfo=UTC))
    )
    projector.apply(
        schedule_version(ids, 3, tz="America/New_York", effective=datetime(2027, 3, 1, tzinfo=UTC))
    )  # not effective yet
    s = hs(store, ids)
    assert s["current_schedule_version_id"] == v2 and s["timezone"] == "Asia/Tokyo"
    assert (
        len(store.query(user_pk(ids.tenant, ids.user), prefix=f"HV#{ids.habit}#")) == 3
    )  # all kept: history is immutable


def test_history_keeps_the_zone_of_the_version_it_was_generated_under(projector, store, ids):
    projector.apply(schedule_version(ids))
    projector.apply(occurrence(ids, D(3), hour=18, tz="Europe/Berlin"))
    projector.apply(
        schedule_version(
            ids,
            2,
            tz="Asia/Tokyo",
            effective=datetime(2026, 12, 8, tzinfo=UTC),
            version_id=str(uuid.uuid4()),
        )
    )
    facts = store.query(user_pk(ids.tenant, ids.user), prefix=f"H#{ids.habit}#D#")
    assert (
        facts[0]["timezone"] == "Europe/Berlin" and facts[0]["schedule_version_id"] == ids.version
    )  # untouched by the later version


def test_a_schedule_event_without_an_owner_needs_a_rebuild_instead_of_a_guess(
    projector, store, ids
):
    e = schedule_version(ids, user=False)
    out = projector.apply(e)
    assert (out.kind, out.detail) == ("INVALID", "needs rebuild")
    assert store.get(f"EVT#{e['event_id']}", "C#analytics")["status"] == "NEEDS_REBUILD"


def test_an_occurrence_without_zone_information_is_kept_but_flagged_and_has_no_invented_timing(
    projector, store, ids
):
    projector.apply(occurrence(ids, D(1), tz=None, sv=None))
    s = hs(store, ids)
    assert s["totals"]["done"] == 1 and s["timing_gaps"] == 1


def test_habit_metadata_is_independent_of_event_order(projector, store, ids):
    pk = user_pk(ids.tenant, ids.user)
    projector.apply(
        envelope(
            ids.tenant,
            "activity.habit.archived",
            {"habit_id": ids.habit, "user_id": ids.user, "removed_open_occurrences": 0},
        )
    )
    projector.apply(
        habit_created(ids, unit="minutes", target=30)
    )  # created arrives after archived: ARCHIVED must stick
    meta = store.get(pk, f"HM#{ids.habit}")
    assert meta["status"] == "ARCHIVED" and meta["unit"] == "minutes" and meta["target_value"] == 30


# ---- challenges ------------------------------------------------------------------------------------------------------------------------
def test_participation_lifecycle_versions_and_post_finalisation_reconciliation(projector, store):
    owner, user, ch = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    t = owner
    projector.apply(challenge_created(owner, ch))
    pid = str(uuid.uuid4())
    seq = [(1, "joined", 0, "ACTIVE", False, False), (3, "progressed", 2, "ACTIVE", False, False), (4, "completed", 5, "COMPLETED", False, False),
           (5, "finalised", 5, "COMPLETED", True, False)]  # fmt: skip
    for v, kind, prog, status, fin, rec in seq:
        assert (
            projector.apply(
                participation(
                    t,
                    user,
                    ch,
                    v,
                    kind=kind,
                    progress=prog,
                    status=status,
                    finalized=fin,
                    reconciled=rec,
                    pid=pid,
                )
            ).kind
            == "APPLIED"
        )
    p = store.get(f"CH#{ch}", f"P#{user}")
    assert (p["progress"], p["status"], p["finalized"], p["entity_version"]) == (
        5,
        "COMPLETED",
        True,
        5,
    )
    # an older event arriving late is stale, never an overwrite
    assert projector.apply(participation(t, user, ch, 3, progress=2, pid=pid)).kind == "STALE"
    # a valid committed correction AFTER finalisation (reconciliation): progress changes again at a higher entity version
    out = projector.apply(
        participation(
            t, user, ch, 6, progress=6, status="COMPLETED", finalized=True, reconciled=True, pid=pid
        )
    )
    assert out.kind == "APPLIED"
    p = store.get(f"CH#{ch}", f"P#{user}")
    assert (p["progress"], p["reconciled"], p["finalized"]) == (6, True, True)
    assert (
        store.get(user_pk(t, user), f"CHP#{ch}")["progress"] == 6
    )  # the per-user marker moved atomically with the participation


def test_challenge_events_in_any_order_cancel_wins_by_version_and_replays_do_not_double_count(
    projector, store
):
    owner, ch = str(uuid.uuid4()), str(uuid.uuid4())
    cancelled = envelope(
        owner,
        "challenge.challenge.cancelled",
        {
            "challenge_id": ch,
            "owner_tenant_id": owner,
            "cancelled_at": NOW.isoformat(),
            "entity_version": 2,
        },
    )
    assert projector.apply(cancelled).kind == "APPLIED"
    assert (
        projector.apply(challenge_created(owner, ch, version=1)).kind == "STALE"
    )  # created (v1) arrives after cancelled (v2)
    meta = store.get(f"CH#{ch}", "META")
    assert meta["status"] == "CANCELLED" and meta["entity_version"] == 2


def test_two_different_participation_states_for_one_version_conflict(projector):
    t, user, ch, pid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    projector.apply(participation(t, user, ch, 2, progress=1, pid=pid))
    assert projector.apply(participation(t, user, ch, 2, progress=2, pid=pid)).kind == "CONFLICT"


def test_a_participant_who_left_is_no_longer_ranked(projector, store):
    t, ch = str(uuid.uuid4()), str(uuid.uuid4())
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    projector.apply(participation(t, a, ch, 1, progress=3))
    projector.apply(participation(t, b, ch, 1, progress=1))
    assert len(store.query(f"CH#{ch}", index="GSI1")) == 2
    projector.apply(participation(t, a, ch, 2, kind="left", progress=3, status="LEFT"))
    ranked = store.query(f"CH#{ch}", index="GSI1")
    assert [r["user_id"] for r in ranked] == [b]


def test_the_leaderboard_index_sorts_best_progress_first(projector, store):
    t, ch = str(uuid.uuid4()), str(uuid.uuid4())
    users = [str(uuid.uuid4()) for _ in range(3)]
    for u, prog in zip(users, (2, 9, 5), strict=True):
        projector.apply(participation(t, u, ch, 1, progress=prog))
    assert [r["progress"] for r in store.query(f"CH#{ch}", index="GSI1")] == [9, 5, 2]


# ---- invalid and ignored input --------------------------------------------------------------------------------------------------------
def test_invalid_ignored_and_unsupported_events_are_classified_without_touching_the_projection(
    projector, store, ids, metrics
):
    assert projector.apply({"nope": 1}).kind == "INVALID"
    assert (
        projector.apply(
            envelope(
                ids.tenant,
                "activity.habit.updated",
                {"habit_id": ids.habit, "user_id": ids.user, "changed_fields": ["name"]},
            )
        ).kind
        == "IGNORED"
    )
    assert projector.apply(envelope(ids.tenant, "something.else", {})).kind == "IGNORED"
    assert (
        projector.apply(
            envelope(ids.tenant, "activity.occurrence.completed", {"status": "DONE"})
        ).kind
        == "INVALID"
    )
    assert store.query(user_pk(ids.tenant, ids.user)) == []
    assert {"EventInvalid", "EventIgnored"} <= set(metrics.names())


def test_future_additive_fields_are_ignored_by_the_consumer(projector, store, ids):
    e = occurrence(ids, D(1))
    e["data"]["some_new_field"] = {"x": 1}
    assert projector.apply(e).kind == "APPLIED"


# ---- freshness of rolling windows ----------------------------------------------------------------------------------------------------
def test_rolling_windows_are_recomputed_when_the_date_changes_without_any_event(
    projector, store, clock, ids
):
    seed(
        projector, ids, [(i, "DONE") for i in range(1, 15)] + [(i, "MISSED") for i in range(15, 20)]
    )
    assert hs(store, ids)["as_of_date"] == "2026-12-09"
    fresh_before = hs(store, ids)["consistency_score"]
    clock.set(NOW + timedelta(days=20))  # the date advances; no event is delivered
    assert projector.refresh_habit(ids.tenant, ids.user, ids.habit) is True
    s = hs(store, ids)
    assert s["as_of_date"] == "2026-12-29" and s["consistency_score"] != fresh_before
    assert (
        projector.refresh_habit(ids.tenant, ids.user, ids.habit) is False
    )  # already current: no rewrite
    assert s["trend"][-1]["iso_week"] == "2026-W53"  # the 8-week window slid with the date


def test_the_operator_sweep_finds_stale_summaries_through_the_index_not_a_scan(
    projector, store, ddb, clock, ids
):
    seed(projector, ids, [(2, "DONE"), (1, "DONE")])
    clock.set(NOW + timedelta(days=2))
    ddb.calls.clear()
    assert projector.refresh_stale() == 1
    assert "scan" not in ddb.calls and hs(store, ids)["as_of_date"] == "2026-12-11"
    assert projector.refresh_stale() == 0


def test_a_local_midnight_that_moves_today_is_refreshed(projector, store, clock, ids):
    seed(projector, ids, [(1, "DONE")])
    clock.set(
        datetime(2026, 12, 9, 23, 30, tzinfo=UTC)
    )  # already 10 Dec in Berlin, still 9 Dec in New York
    assert (
        projector.refresh_habit(ids.tenant, ids.user, ids.habit) is True
        and hs(store, ids)["as_of_date"] == "2026-12-10"
    )


# ---- observability ---------------------------------------------------------------------------------------------------------------------
def test_metrics_and_logs_record_outcomes_with_the_correlation_id_and_no_secrets(
    projector, metrics, ids, caplog
):
    from habitloop_common.logging import correlation_id_var

    seen: list[str] = []

    class Spy(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(correlation_id_var.get())

    logging.getLogger("habitloop.audit").addHandler(spy := Spy())
    caplog.set_level(logging.INFO)
    e = occurrence(ids, D(1))
    projector.apply(e)
    projector.apply(e)
    logging.getLogger("habitloop.audit").removeHandler(spy)
    names = metrics.names()
    assert {"EventApplied", "EventDuplicate", "ProjectionLatencyMs", "ProjectionLagSeconds"} <= set(
        names
    )
    audit = [r for r in caplog.records if r.name == "habitloop.audit"]
    assert any(getattr(r, "event", "") == "analytics.event.applied" for r in audit)
    text = " ".join(str(r.__dict__) for r in caplog.records)
    assert "Bearer" not in text and "eyJ" not in text
    assert seen and set(seen) == {
        "corr-analytics-1"
    }  # every audit line carried the event's correlation id
