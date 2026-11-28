"""Schedule versions, effective boundaries, occurrence generation, DST, concurrency."""

from __future__ import annotations

import itertools
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from habitloop_common.database import Database
from hl_activity.maintenance import close_overdue, materialize_all, run_once
from sqlalchemy import text

pytestmark = pytest.mark.integration
BASE = "/api/activity/v1"


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def edit(api, client, who, habit_id, **over):
    return client.patch(
        f"{BASE}/habits/{habit_id}/schedule", json=api.schedule(**over), headers=who.auth
    )


def test_edit_takes_effect_at_the_next_local_midnight_and_leaves_today_untouched(api, client):
    me = api.person()
    habit = api.create_habit(me)
    h, v1 = habit["id"], habit["schedule"]
    r = edit(api, client, me, h, frequency="WEEKLY_DAYS", weekdays=[1, 3, 5])
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2["version_number"] == 2 and v2["effective_from"] == "2026-12-06"
    assert _dt(v2["effective_from_utc"]) == datetime(
        2026, 12, 5, 23, 0, tzinfo=UTC
    )  # Berlin midnight
    detail = client.get(f"{BASE}/habits/{h}", headers=me.auth).json()
    assert detail["schedule"]["id"] == v1["id"] and detail["pending_schedule"]["id"] == v2["id"]
    occ = {o["local_date"]: o for o in api.occurrences(me, h, "2026-12-05", "2026-12-31")}
    assert occ["2026-12-05"]["schedule_version_id"] == v1["id"]  # today keeps the old version
    assert "2026-12-06" not in occ  # Sunday: not scheduled under v2
    assert all(o["schedule_version_id"] == v2["id"] for d, o in occ.items() if d >= "2026-12-06")
    assert sorted(occ)[1:] == [
        "2026-12-07",
        "2026-12-09",
        "2026-12-11",
        "2026-12-14",
        "2026-12-16",
        "2026-12-18",
    ]


def test_schedule_history_lists_every_version(api, client):
    me = api.person()
    habit = api.create_habit(me)
    edit(api, client, me, habit["id"], frequency="WEEKLY_DAYS", weekdays=[2])
    versions = client.get(f"{BASE}/habits/{habit['id']}/schedule-versions", headers=me.auth).json()
    assert [(v["version_number"], v["superseded"]) for v in versions] == [(1, False), (2, False)]
    assert versions[0]["frequency"] == "DAILY" and versions[1]["weekdays"] == [2]


def test_later_edits_before_the_boundary_replace_earlier_pending_versions(api, client):
    me = api.person()
    habit = api.create_habit(me)
    h = habit["id"]
    v2 = edit(api, client, me, h, frequency="WEEKLY_DAYS", weekdays=[1, 3, 5]).json()
    v3 = edit(api, client, me, h, frequency="WEEKLY_DAYS", weekdays=[2, 4]).json()
    versions = client.get(f"{BASE}/habits/{h}/schedule-versions", headers=me.auth).json()
    assert [(v["version_number"], v["superseded"]) for v in versions] == [
        (1, False),
        (2, True),
        (3, False),
    ]
    detail = client.get(f"{BASE}/habits/{h}", headers=me.auth).json()
    assert detail["pending_schedule"]["id"] == v3["id"] and v2["id"] != v3["id"]
    dates = [o["local_date"] for o in api.occurrences(me, h, "2026-12-06", "2026-12-31")]
    assert dates == ["2026-12-08", "2026-12-10", "2026-12-15", "2026-12-17"]  # only Tue/Thu survive


def test_an_identical_schedule_is_rejected_but_reverting_a_pending_change_is_allowed(api, client):
    me = api.person()
    habit = api.create_habit(me)
    h = habit["id"]
    r = edit(api, client, me, h)  # same as the schedule in force
    assert r.status_code == 409 and r.json()["code"] == "SCHEDULE_UNCHANGED"
    assert edit(api, client, me, h, frequency="WEEKLY_DAYS", weekdays=[1]).status_code == 200
    reverted = edit(api, client, me, h)  # back to the original while a change is pending
    assert reverted.status_code == 200 and reverted.json()["frequency"] == "DAILY"
    assert len(api.occurrences(me, h, "2026-12-06", "2026-12-19")) == 14


@pytest.mark.parametrize(
    ("zone", "effective_from", "effective_utc"),
    [
        ("America/Los_Angeles", "2026-12-06", datetime(2026, 12, 6, 8, 0, tzinfo=UTC)),
        ("Asia/Tokyo", "2026-12-07", datetime(2026, 12, 6, 15, 0, tzinfo=UTC)),
    ],
)
def test_changing_the_time_zone_never_overlaps_occurrences(
    api, client, zone, effective_from, effective_utc
):
    me = api.person()
    habit = api.create_habit(me)
    r = edit(api, client, me, habit["id"], timezone=zone)
    assert r.status_code == 200 and r.json()["timezone"] == zone
    assert r.json()["effective_from"] == effective_from
    assert _dt(r.json()["effective_from_utc"]) == effective_utc
    rows = api.occurrences(me, habit["id"], "2026-12-05", "2026-12-31")
    for earlier, later in itertools.pairwise(rows):
        assert _dt(earlier["closes_at"]) <= _dt(
            later["window_start_utc"]
        )  # strictly ordered in time
    assert rows[0]["local_date"] == "2026-12-05"  # today still belongs to the Berlin version


def test_crossing_the_boundary_activates_the_new_version_and_preserves_history(api, client, clock):
    me = api.person()
    habit = api.create_habit(me)
    h = habit["id"]
    done = api.log(me, h, logged_at="2026-12-05T09:00:00Z")
    assert done.status_code == 201
    before = api.occurrence_on(me, h, "2026-12-05")
    v2 = edit(api, client, me, h, frequency="WEEKLY_DAYS", weekdays=[1, 3, 5]).json()
    clock.set(datetime(2026, 12, 5, 23, 30, tzinfo=UTC))  # 00:30 on Sunday 6 Dec in Berlin
    detail = client.get(f"{BASE}/habits/{h}", headers=me.auth).json()
    assert detail["schedule"]["id"] == v2["id"] and detail["pending_schedule"] is None
    after = api.occurrence_on(me, h, "2026-12-05")
    for field in (
        "status",
        "progress_value",
        "completed_at",
        "state_version",
        "schedule_version_id",
        "late",
    ):
        assert after[field] == before[field], field  # earned credit and history are untouched
    assert after["schedule_version_id"] == habit["schedule"]["id"]
    assert (
        client.get(f"{BASE}/occurrences/today", headers=me.auth).json() == []
    )  # Sunday: no occurrence
    logs = client.get(f"{BASE}/habits/{h}/logs", headers=me.auth).json()
    assert len(logs) == 1 and logs[0]["occurrence_id"] == before["id"]


def test_occurrence_generation_and_closing_are_idempotent(api, scheduler_url, clock):
    me = api.person()
    habit = api.create_habit(me)
    db = Database(scheduler_url, "activity.habits")
    try:
        run_once(db, clock)  # other data in the shared test database may also be processed
        assert (
            len(api.occurrences(me, habit["id"], "2026-12-05", "2026-12-31")) == 14
        )  # nothing due yet
        clock.advance(timedelta(days=3))  # Tuesday 8 Dec 10:00Z: 5, 6 and 7 Dec have closed
        grown = run_once(db, clock)
        assert grown.occurrences_created >= 3 and grown.occurrences_closed >= 3
        again = run_once(db, clock)
        assert (again.occurrences_created, again.occurrences_closed) == (
            0,
            0,
        )  # repeatable, no change
    finally:
        db.dispose()
    rows = api.occurrences(me, habit["id"], "2026-12-05", "2026-12-31")
    assert len({r["local_date"] for r in rows}) == len(rows)  # no duplicate occurrences
    assert [r["status"] for r in rows[:3]] == ["MISSED"] * 3 and rows[3]["status"] == "OPEN"
    assert rows[-1]["local_date"] == "2026-12-21"  # horizon: today + 13 local days


def test_concurrent_schedule_edits_leave_exactly_one_pending_version(api, app, migrator_engine):
    me = api.person()
    habit = api.create_habit(me)
    h = habit["id"]
    patterns = [[1], [2], [3], [4], [5], [6], [1, 2], [3, 4]]

    def attempt(weekdays: list[int]) -> int:
        with TestClient(app, raise_server_exceptions=False) as c:
            return c.patch(
                f"{BASE}/habits/{h}/schedule",
                json=api.schedule(frequency="WEEKLY_DAYS", weekdays=weekdays),
                headers=me.auth,
            ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(attempt, patterns))
    assert codes == [200] * 8, codes  # serialised by the habit row lock; every edit is valid
    with migrator_engine.connect() as conn:
        live = conn.execute(
            text(
                "SELECT count(*) FILTER (WHERE superseded_at IS NULL), count(*) FILTER (WHERE superseded_at IS NOT NULL),"
                " count(DISTINCT version_number), count(*) FROM activity.habit_schedule_versions WHERE habit_id = :h"
            ),
            {"h": h},
        ).one()
        duplicates = conn.execute(
            text(
                "SELECT count(*) - count(DISTINCT local_date) FROM activity.occurrences WHERE habit_id = :h"
            ),
            {"h": h},
        ).scalar_one()
        stale = conn.execute(
            text(
                "SELECT count(*) FROM activity.occurrences o JOIN activity.habit_schedule_versions v "
                "ON v.id = o.schedule_version_id WHERE o.habit_id = :h AND v.superseded_at IS NOT NULL"
            ),
            {"h": h},
        ).scalar_one()
    assert live == (2, 7, 9, 9)  # v1 + one pending, seven superseded, versions numbered 1..9
    assert (
        duplicates == 0 and stale == 0
    )  # no duplicate occurrences, none left on a superseded version


def test_concurrent_occurrence_materialisation_creates_each_occurrence_once(
    api, scheduler_url, clock, migrator_engine
):
    me = api.person()
    habit = api.create_habit(me)
    clock.advance(timedelta(days=5))  # 10 Dec: horizon now reaches 23 Dec
    dbs = [
        Database(scheduler_url, "activity.habits", pool_size=1, max_overflow=0) for _ in range(6)
    ]
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            created = list(pool.map(lambda d: materialize_all(d, clock), dbs))
    finally:
        for d in dbs:
            d.dispose()
    assert sum(created) >= 5  # the five new days, created exactly once across all workers
    with migrator_engine.connect() as conn:
        n, distinct = conn.execute(
            text(
                "SELECT count(*), count(DISTINCT local_date) FROM activity.occurrences WHERE habit_id = :h"
            ),
            {"h": habit["id"]},
        ).one()
    assert n == distinct == 19  # 5 Dec .. 23 Dec


def test_a_closed_occurrence_is_never_regenerated_or_removed_by_a_schedule_change(
    api, client, clock, scheduler_url
):
    me = api.person()
    habit = api.create_habit(me)
    db = Database(scheduler_url, "activity.habits")
    try:
        clock.advance(timedelta(days=2))  # 7 Dec: 5 and 6 Dec closed
        close_overdue(db, clock)
    finally:
        db.dispose()
    assert (
        edit(api, client, me, habit["id"], frequency="WEEKLY_DAYS", weekdays=[2]).status_code == 200
    )
    rows = api.occurrences(me, habit["id"], "2026-12-05", "2026-12-07")
    assert [(r["local_date"], r["status"]) for r in rows] == [
        ("2026-12-05", "MISSED"), ("2026-12-06", "MISSED"), ("2026-12-07", "OPEN"),
    ]  # fmt: skip


def test_dst_days_have_correct_windows_and_lengths(api, client, clock):
    me = api.person()
    clock.set(datetime(2026, 3, 6, 15, 0, tzinfo=UTC))  # Friday 10:00 EST
    spring = api.create_habit(
        me,
        schedule=api.schedule(
            timezone="America/New_York", window_start="02:30", window_end="23:00"
        ),
    )
    rows = {
        o["local_date"]: o for o in api.occurrences(me, spring["id"], "2026-03-06", "2026-03-12")
    }
    gap = rows["2026-03-08"]
    assert _dt(gap["window_start_utc"]) == datetime(
        2026, 3, 8, 7, 30, tzinfo=UTC
    )  # 02:30 gap -> 03:30 EDT
    assert _dt(gap["closes_at"]) - _dt(rows["2026-03-07"]["closes_at"]) == timedelta(hours=23)
    assert _dt(gap["late_deadline"]) - _dt(gap["closes_at"]) == timedelta(hours=24)  # elapsed hours

    clock.set(datetime(2026, 10, 30, 15, 0, tzinfo=UTC))
    autumn = api.create_habit(
        me,
        schedule=api.schedule(
            timezone="America/New_York", window_start="01:30", window_end="23:00"
        ),
    )
    rows = {
        o["local_date"]: o for o in api.occurrences(me, autumn["id"], "2026-10-30", "2026-11-05")
    }
    fold = rows["2026-11-01"]
    assert _dt(fold["window_start_utc"]) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    )  # first 01:30 (EDT)
    assert _dt(fold["closes_at"]) - _dt(rows["2026-10-31"]["closes_at"]) == timedelta(hours=25)


def test_the_maintenance_command_line_runs_once_and_exits_cleanly(
    monkeypatch, scheduler_url, caplog
):
    import hl_activity.maintenance as maintenance

    monkeypatch.setenv("HL_SCHEDULER_DB_URL", scheduler_url)
    monkeypatch.setattr("sys.argv", ["hl_activity.maintenance", "--once"])
    with caplog.at_level("INFO", logger="habitloop.activity.maintenance"):
        assert maintenance.main() == 0
    record = next(r for r in caplog.records if r.getMessage() == "maintenance run")
    assert hasattr(record, "occurrences_created") and hasattr(record, "occurrences_closed")
