"""Recommendation generation against REAL Analytics projections (Activity events -> relay -> queue -> consumer -> DynamoDB).

No analytics input is mocked: every history below is produced through the Activity API with an injected clock, so the
rules read exactly what the production chain would project.
"""

from __future__ import annotations

from datetime import date

import pytest

pytestmark = pytest.mark.integration
REC = "/api/recommendation/v1"
FIRST = date(
    2026, 12, 1
)  # a Tuesday; today is 2026-12-29, so the observation window is [1 Dec, 28 Dec]
DAYS = 28


def evening(_: date) -> float:
    return 18.5  # every day completed around 18:30 local while the schedule starts at 07:00


def make_habit(world, who, **kw):
    world.at(2026, 12, 1, 5)
    return world.habit(who, **kw)


def test_r1_timing_recommendation_from_real_history(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    r = world.generate(alice, habit)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "RECOMMENDED"
    rec = body["recommendation"]
    assert rec["rule"] == "R1" and rec["type"] == "TIMING_SHIFT" and rec["status"] == "ACTIVE"
    assert rec["original_schedule"]["window_start"] == "07:00:00"
    assert (
        rec["proposed_schedule"]["window_start"] == "18:00:00"
        and rec["proposed_schedule"]["window_end"] == "21:00:00"
    )
    assert "28 of your 28 completions (100.0%)" in rec["explanation"]
    assert rec["evidence"]["best_bucket"] == {
        "start": "18:00",
        "end": "20:00",
        "count": 28,
        "share_pct": 100.0,
    }
    assert rec["observation_window"] == {
        "from_date": "2026-12-01",
        "to_date": "2026-12-28",
        "as_of_date": "2026-12-29",
    }
    assert (
        rec["source_schedule_version"] == 1
        and rec["analytics_basis"]["dashboard_version"] is not None
    )


def test_r2_frequency_reduction_from_real_history(world):
    alice = world.person()
    habit = make_habit(world, alice, frequency="WEEKLY_DAYS", weekdays=[1, 2, 3, 4, 5])

    def hour(day: date):
        if day.isoweekday() in (6, 7):
            return None
        if day.isoweekday() == 2 and day != date(2026, 12, 22):
            return None  # Tuesdays are missed except the last one: 1 of 4
        return 7.5

    world.prepare(alice, habit, FIRST, DAYS, hour)
    # Saturdays and Sundays are unscheduled: they produce no occurrence, so they are neither missed nor counted
    rec = world.generate(alice, habit).json()["recommendation"]
    assert rec["rule"] == "R2" and rec["proposed_schedule"]["weekdays"] == [1, 3, 4, 5]
    assert rec["evidence"]["weekday_name"] == "Tuesday" and (
        rec["evidence"]["weekday_done"],
        rec["evidence"]["weekday_closed"],
    ) == (1, 4)
    assert (
        "1 of 4 scheduled Tuesdays (25.0%)" in rec["explanation"]
        and "85.0% overall (17 of 20)" in rec["explanation"]
    )


def test_r3_frequency_increase_from_real_history(world):
    alice = world.person()
    habit = make_habit(world, alice, frequency="WEEKLY_DAYS", weekdays=[1, 2, 3, 4, 5, 6])
    world.prepare(alice, habit, FIRST, DAYS, lambda d: None if d.isoweekday() == 7 else 7.5)
    rec = world.generate(alice, habit).json()["recommendation"]
    assert rec["rule"] == "R3" and rec["type"] == "FREQUENCY_INCREASE"
    assert rec["proposed_schedule"]["frequency"] == "DAILY" and rec["proposed_schedule"][
        "weekdays"
    ] == [1, 2, 3, 4, 5, 6, 7]
    assert rec["evidence"]["added_weekday_name"] == "Sunday" and rec["evidence"]["last7_done"] == 6


def test_insufficient_history_is_explained_and_creates_nothing(world):
    alice = world.person()
    world.at(2026, 12, 23, 5)
    habit = world.habit(alice)
    world.prepare(alice, habit, date(2026, 12, 23), 6, evening)  # six closed days only
    world.at(2026, 12, 29)
    body = world.generate(alice, habit).json()
    assert body["outcome"] == "INSUFFICIENT_HISTORY" and body["recommendation"] is None
    assert body["needs"] == {
        "closed_required": 14,
        "closed_observed": 6,
        "done_required": 8,
        "done_observed": 6,
    }
    assert "14 closed" in body["message"] and "6 closed" in body["message"]
    assert world.rec.get(f"{REC}/recommendations", headers=alice.auth).json() == []


def test_enough_closed_occurrences_but_fewer_than_eight_done_is_insufficient(world):
    alice = world.person()
    habit = make_habit(
        world, alice
    )  # created 1 Dec, only the last 7 days are completed: 28 closed, 7 done
    world.prepare(
        alice, habit, FIRST, DAYS, lambda d: evening(d) if d >= date(2026, 12, 22) else None
    )
    needs = world.generate(alice, habit).json()["needs"]
    assert needs["closed_observed"] == 28 and needs["done_observed"] == 7


def test_exactly_14_closed_and_8_done_is_eligible(world):
    alice = world.person()
    world.at(2026, 12, 15, 5)
    habit = world.habit(
        alice
    )  # 14 days (15-28 Dec), 8 of them completed in the evening, 6 left to close as missed
    world.prepare(
        alice,
        habit,
        date(2026, 12, 15),
        14,
        lambda d: evening(d) if d.day % 2 == 0 or d.day == 15 else None,
    )
    body = world.generate(alice, habit).json()
    assert body["outcome"] != "INSUFFICIENT_HISTORY", body


def test_no_qualifying_recommendation_is_a_distinct_outcome(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(
        alice, habit, FIRST, DAYS, lambda d: 7.5
    )  # completed in the schedule's own slot, every day
    body = world.generate(alice, habit).json()
    assert (
        body["outcome"] == "NO_QUALIFYING_RECOMMENDATION"
        and body["recommendation"] is None
        and body["needs"] is None
    )


def test_generation_is_idempotent_and_keeps_one_active_proposal(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    first = world.generate(alice, habit).json()
    again = world.generate(alice, habit).json()
    assert (
        again["outcome"] == "EXISTING"
        and again["recommendation"]["id"] == first["recommendation"]["id"]
    )
    listed = world.rec.get(f"{REC}/recommendations?status=ACTIVE", headers=alice.auth).json()
    assert [r["id"] for r in listed] == [first["recommendation"]["id"]]


def test_a_pending_schedule_change_blocks_generation_and_stales_the_old_proposal(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec_id = world.generate(alice, habit).json()["recommendation"]["id"]
    edit = world.activity.patch(
        f"/api/activity/v1/habits/{habit}/schedule",
        json={
            "frequency": "DAILY",
            "window_start": "08:00",
            "window_end": "21:00",
            "timezone": "Europe/Berlin",
        },
        headers=alice.auth,
    )
    assert edit.status_code == 200
    body = world.generate(alice, habit).json()
    assert body["outcome"] == "BLOCKED" and body["reason"] == "PENDING_SCHEDULE_CHANGE"
    detail = world.rec.get(f"{REC}/recommendations/{rec_id}", headers=alice.auth).json()
    assert detail["status"] == "STALE" and detail["stale_reason"] == "SCHEDULE_CHANGED"
    assert [h["to_status"] for h in detail["history"]] == ["ACTIVE", "STALE"]


def test_a_schedule_change_resets_the_evidence_to_the_current_version(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec_id = world.generate(alice, habit).json()["recommendation"]["id"]
    assert world.accept(alice, rec_id).status_code == 200
    world.at(2026, 12, 30, 10)  # the new version is in force from the next local midnight
    world.flush()
    body = world.generate(alice, habit).json()
    assert body["outcome"] == "INSUFFICIENT_HISTORY"  # the old version's 28 days no longer count
    assert body["needs"]["closed_observed"] == 0


def test_a_dismissed_proposal_is_not_regenerated_immediately(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec_id = world.generate(alice, habit).json()["recommendation"]["id"]
    assert world.dismiss(alice, rec_id, "not now").status_code == 200
    blocked = world.generate(alice, habit).json()
    assert blocked["outcome"] == "BLOCKED" and blocked["reason"] == "DISMISSED_COOLDOWN"
    assert (
        world.generate(alice, habit).json()["reason"] == "DISMISSED_COOLDOWN"
    )  # a page reload does not bring it back


def test_a_dismissed_proposal_becomes_eligible_again_after_the_cooldown(world):
    from sqlalchemy import create_engine, text

    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec_id = world.generate(alice, habit).json()["recommendation"]["id"]
    world.dismiss(alice, rec_id)
    engine = create_engine(world.urls["migrator"])
    with (
        engine.begin() as conn
    ):  # simulate 15 days passing for the decision without moving the shared analytics clock
        conn.execute(
            text(
                "UPDATE recommendation.recommendations SET decided_at = decided_at - interval '15 days' WHERE id = :i"
            ),
            {"i": rec_id},
        )
    engine.dispose()
    again = world.generate(alice, habit).json()
    assert again["outcome"] == "RECOMMENDED" and again["recommendation"]["id"] != rec_id


def test_an_unknown_or_foreign_habit_is_404(world):
    alice, bob = world.person(), world.person()
    habit = make_habit(world, alice)
    assert world.generate(bob, habit).status_code == 404
    assert world.generate(alice, "00000000-0000-4000-8000-000000000001").status_code == 404


def test_recommendation_input_is_the_only_statistics_read(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    world.link.calls.clear()
    world.generate(alice, habit)
    paths = [p for _, p, _ in world.link.calls]
    assert any(p.endswith(f"/habits/{habit}/recommendation-input") for p in paths)
    assert not any(
        "/summary" in p or "/dashboard" in p or "/timing-profile" in p or "/cohort" in p
        for p in paths
    )
    assert all(p.startswith(("/api/activity/", "/api/analytics/")) for p in paths)


def test_an_archived_habit_blocks_generation_and_stales_the_open_proposal(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    rec_id = world.generate(alice, habit).json()["recommendation"]["id"]
    assert (
        world.activity.post(
            f"/api/activity/v1/habits/{habit}/archive", headers=alice.auth
        ).status_code
        == 200
    )
    body = world.generate(alice, habit).json()
    assert body["outcome"] == "BLOCKED" and body["reason"] == "HABIT_ARCHIVED"
    detail = world.rec.get(f"{REC}/recommendations/{rec_id}", headers=alice.auth).json()
    assert detail["status"] == "STALE" and detail["stale_reason"] == "HABIT_ARCHIVED"


def test_analytics_that_has_not_caught_up_with_the_schedule_is_reported_not_guessed(world):
    alice = world.person()
    habit = make_habit(world, alice)
    world.prepare(alice, habit, FIRST, DAYS, evening)
    edit = world.activity.patch(
        f"/api/activity/v1/habits/{habit}/schedule",
        json={
            "frequency": "DAILY",
            "window_start": "08:00",
            "window_end": "21:00",
            "timezone": "Europe/Berlin",
        },
        headers=alice.auth,
    )
    assert edit.status_code == 200
    world.at(2026, 12, 30, 10)  # the new version is now in force in Activity ...
    body = world.generate(alice, habit).json()  # ... but its event has not been projected yet
    assert (
        body["outcome"] == "BLOCKED"
        and body["reason"] == "ANALYTICS_BEHIND"
        and body["recommendation"] is None
    )
    world.flush()
    assert (
        world.generate(alice, habit).json()["outcome"] == "INSUFFICIENT_HISTORY"
    )  # caught up: the new version has no history yet


def test_without_configured_upstream_services_generation_and_acceptance_fail_closed(world):
    alice = world.person()
    habit = make_habit(world, alice)
    service = world.rec.app.state.recommendation_service
    real, service._upstream = service._upstream, None
    try:
        r = world.generate(alice, habit)
        assert r.status_code == 503 and r.json()["code"] == "NOT_CONFIGURED"
        assert world.accept(alice, "00000000-0000-4000-8000-000000000001").status_code == 503
    finally:
        service._upstream = real
