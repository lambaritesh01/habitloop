"""Unit tests (no database): schedule mathematics, DST, effective boundaries, validation models."""

from __future__ import annotations

import itertools
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from hl_activity import schedule as s
from hl_activity.events import EVENT_TYPES, json_schemas, validate_event
from hl_activity.schemas import HabitCreate, HabitPatch, LogCreate, ScheduleIn
from pydantic import ValidationError

NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")
LA = ZoneInfo("America/Los_Angeles")
TOKYO = ZoneInfo("Asia/Tokyo")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# ---- DST: gaps move forward, ambiguous times use the first occurrence --------------------------
@pytest.mark.parametrize(
    ("day", "at", "tz", "expected"),
    [
        (
            date(2026, 3, 8),
            time(2, 30),
            NY,
            utc(2026, 3, 8, 7, 30),
        ),  # gap: 02:30 does not exist -> 03:30 EDT
        (
            date(2026, 11, 1),
            time(1, 30),
            NY,
            utc(2026, 11, 1, 5, 30),
        ),  # ambiguous: first (EDT) occurrence
        (date(2026, 3, 29), time(2, 30), BERLIN, utc(2026, 3, 29, 1, 30)),  # gap -> 03:30 CEST
        (
            date(2026, 10, 25),
            time(2, 30),
            BERLIN,
            utc(2026, 10, 25, 0, 30),
        ),  # ambiguous: first (CEST)
        (date(2026, 12, 5), time(7, 0), BERLIN, utc(2026, 12, 5, 6, 0)),  # ordinary day
        (date(2026, 7, 1), time(7, 0), NY, utc(2026, 7, 1, 11, 0)),  # summer offset
        (date(2026, 12, 5), time(7, 0), ZoneInfo("Asia/Kolkata"), utc(2026, 12, 5, 1, 30)),
        (date(2026, 12, 5), time(7, 0), ZoneInfo("UTC"), utc(2026, 12, 5, 7, 0)),
    ],
)
def test_local_to_utc_applies_the_approved_dst_rules(day, at, tz, expected):
    assert s.local_to_utc(day, at, tz) == expected


def test_a_local_midnight_that_does_not_exist_moves_forward():
    # São Paulo started DST at midnight on 2018-11-04: 00:00 never happened, the day begins at 01:00 -02
    sao_paulo = ZoneInfo("America/Sao_Paulo")
    assert s.day_start(date(2018, 11, 4), sao_paulo) == utc(2018, 11, 4, 3, 0)


@pytest.mark.parametrize(
    ("day", "tz", "hours"),
    [
        (date(2026, 3, 8), NY, 23),
        (date(2026, 11, 1), NY, 25),
        (date(2026, 3, 29), BERLIN, 23),
        (date(2026, 10, 25), BERLIN, 25),
        (date(2026, 12, 5), BERLIN, 24),
    ],
)
def test_a_local_day_is_half_open_and_closes_at_the_next_local_midnight(day, tz, hours):
    start, closes = s.day_bounds(day, tz)
    assert closes - start == timedelta(hours=hours)
    assert closes == s.day_start(day + timedelta(days=1), tz)


def test_the_late_window_is_24_elapsed_hours_even_across_a_dst_change():
    # closes_at of 7 March = local midnight starting 8 March (the 23-hour DST day)
    _, closes = s.day_bounds(date(2026, 3, 7), NY)
    deadline = closes + s.LATE_WINDOW
    assert deadline - closes == timedelta(hours=24)  # elapsed time, exactly
    # ...which is 01:00 EDT on 9 March: 25 local clock hours later because 8 March has only 23
    assert (deadline.astimezone(NY).day, deadline.astimezone(NY).hour) == (9, 1)


# ---- effective boundaries -----------------------------------------------------------------------
def test_next_local_midnight_uses_the_zone_in_force():
    now = utc(2026, 12, 5, 10, 0)  # 11:00 in Berlin on Saturday 5 December
    assert s.next_local_midnight(now, BERLIN) == utc(2026, 12, 5, 23, 0)
    assert s.next_local_midnight(now, TOKYO) == utc(
        2026, 12, 5, 15, 0
    )  # 19:00 Tokyo -> midnight in 5 h


def test_next_local_midnight_before_a_dst_change():
    assert s.next_local_midnight(utc(2026, 3, 7, 20, 0), NY) == utc(
        2026, 3, 8, 5, 0
    )  # EST midnight
    assert s.next_local_midnight(utc(2026, 3, 8, 10, 0), NY) == utc(
        2026, 3, 9, 4, 0
    )  # EDT midnight


def test_first_habit_version_starts_with_todays_local_date():
    day, instant = s.first_version_effective(utc(2026, 12, 5, 10, 0), BERLIN)
    assert (day, instant) == (date(2026, 12, 5), utc(2026, 12, 4, 23, 0))
    assert instant <= utc(2026, 12, 5, 10, 0)  # already in force


def test_same_zone_edit_takes_effect_tomorrow_at_the_boundary():
    day, instant = s.edit_version_effective(utc(2026, 12, 5, 10, 0), BERLIN, BERLIN)
    assert (day, instant) == (date(2026, 12, 6), utc(2026, 12, 5, 23, 0))


def test_zone_change_never_overlaps_and_may_leave_a_gap_under_a_day():
    now = utc(2026, 12, 5, 10, 0)
    boundary = s.next_local_midnight(now, BERLIN)
    for new_zone in (LA, TOKYO, ZoneInfo("Pacific/Kiritimati"), ZoneInfo("Etc/GMT+12")):
        day, instant = s.edit_version_effective(now, BERLIN, new_zone)
        assert instant >= boundary, new_zone  # never before today's occurrence closes
        assert instant - boundary < timedelta(hours=26), new_zone
        assert s.day_start(day, new_zone) == instant
    assert s.edit_version_effective(now, BERLIN, LA) == (date(2026, 12, 6), utc(2026, 12, 6, 8, 0))
    assert s.edit_version_effective(now, BERLIN, TOKYO) == (
        date(2026, 12, 7),
        utc(2026, 12, 6, 15, 0),
    )


def test_first_date_at_or_after_is_exact_on_the_boundary():
    boundary = utc(2026, 12, 5, 23, 0)
    assert s.first_date_at_or_after(boundary, BERLIN) == date(2026, 12, 6)
    assert s.first_date_at_or_after(boundary + timedelta(microseconds=1), BERLIN) == date(
        2026, 12, 7
    )


# ---- occurrence generation --------------------------------------------------------------------------
def _schedule(days=(1, 2, 3, 4, 5, 6, 7), tz="Europe/Berlin", ws=time(7, 0), we=time(9, 0)):
    return s.Schedule("DAILY" if len(days) == 7 else "WEEKLY_DAYS", tuple(days), ws, we, tz)


def test_daily_rows_cover_every_day_and_are_contiguous():
    rows = s.occurrence_rows(
        _schedule(), effective_from=date(2026, 12, 5), next_effective_utc=None,
        from_date=date(2026, 12, 5), to_date=date(2026, 12, 18),
    )  # fmt: skip
    assert len(rows) == 14
    for a, b in itertools.pairwise(rows):
        assert a["closes_at"] == b["day_start_utc"]  # no gap, no overlap within one zone


def test_weekly_days_rows_follow_the_iso_weekdays():
    rows = s.occurrence_rows(
        _schedule(days=(1, 3, 5)), effective_from=date(2026, 12, 5), next_effective_utc=None,
        from_date=date(2026, 12, 5), to_date=date(2026, 12, 18),
    )  # fmt: skip
    dates = [date.fromisoformat(r["local_date"]) for r in rows]
    assert dates == [date(2026, 12, d) for d in (7, 9, 11, 14, 16, 18)]
    assert all(d.isoweekday() in (1, 3, 5) for d in dates)


def test_generation_is_deterministic_and_respects_the_next_version_boundary():
    kwargs = {
        "effective_from": date(2026, 12, 5),
        "from_date": date(2026, 12, 5),
        "to_date": date(2026, 12, 18),
    }
    first = s.occurrence_rows(_schedule(), next_effective_utc=None, **kwargs)
    assert first == s.occurrence_rows(_schedule(), next_effective_utc=None, **kwargs)
    cut = s.occurrence_rows(_schedule(), next_effective_utc=utc(2026, 12, 8, 23, 0), **kwargs)
    assert [r["local_date"] for r in cut] == [
        "2026-12-05",
        "2026-12-06",
        "2026-12-07",
        "2026-12-08",
    ]


def test_rows_never_precede_the_effective_date_and_windows_stay_inside_the_day():
    rows = s.occurrence_rows(
        _schedule(), effective_from=date(2026, 12, 10), next_effective_utc=None,
        from_date=date(2026, 12, 1), to_date=date(2026, 12, 12),
    )  # fmt: skip
    assert rows[0]["local_date"] == "2026-12-10"
    for r in rows:
        assert r["day_start_utc"] <= r["window_start_utc"] < r["window_end_utc"] <= r["closes_at"]


def test_dst_days_get_the_right_window_and_length():
    rows = s.occurrence_rows(
        s.Schedule("DAILY", (1, 2, 3, 4, 5, 6, 7), time(2, 30), time(23, 0), "America/New_York"),
        effective_from=date(2026, 3, 7), next_effective_utc=None,
        from_date=date(2026, 3, 7), to_date=date(2026, 3, 9),
    )  # fmt: skip
    dst_day = next(r for r in rows if r["local_date"] == "2026-03-08")
    assert dst_day["window_start_utc"] == "2026-03-08T07:30:00+00:00"  # 02:30 gap -> 03:30 EDT
    start = datetime.fromisoformat(dst_day["day_start_utc"])
    assert datetime.fromisoformat(dst_day["closes_at"]) - start == timedelta(hours=23)


# ---- validation models -----------------------------------------------------------------------------------
def _sched(**over):
    body = {
        "frequency": "DAILY",
        "timezone": "Europe/Berlin",
        "window_start": "07:00",
        "window_end": "09:00",
    }
    body.update(over)
    return body


def test_valid_daily_and_weekly_schedules_are_accepted():
    daily = ScheduleIn(**_sched())
    assert daily.frequency == "DAILY" and daily.weekdays == [1, 2, 3, 4, 5, 6, 7]
    weekly = ScheduleIn(**_sched(frequency="WEEKLY_DAYS", weekdays=[5, 1, 3]))
    assert weekly.weekdays == [1, 3, 5]  # sorted
    assert weekly.to_schedule().window_start == time(7, 0)


def test_seven_distinct_weekdays_normalise_to_daily():
    schedule = ScheduleIn(**_sched(frequency="WEEKLY_DAYS", weekdays=[7, 6, 5, 4, 3, 2, 1]))
    assert schedule.frequency == "DAILY" and schedule.weekdays == [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize(
    "override",
    [
        {"frequency": "WEEKLY_DAYS", "weekdays": [1, 1, 3]},  # duplicate
        {"frequency": "WEEKLY_DAYS", "weekdays": []},
        {"frequency": "WEEKLY_DAYS"},  # missing weekdays
        {"frequency": "WEEKLY_DAYS", "weekdays": [0, 1]},
        {"frequency": "WEEKLY_DAYS", "weekdays": [1, 8]},
        {"frequency": "DAILY", "weekdays": [1, 2, 3]},  # DAILY means all seven
        {"frequency": "MONTHLY"},
        {"timezone": "Mars/Olympus"},
        {"timezone": ""},
        {"window_start": "09:00", "window_end": "07:00"},  # would cross midnight / inverted
        {"window_start": "09:00", "window_end": "09:00"},  # empty window
        {"window_start": "22:00", "window_end": "02:00"},  # overnight window rejected
        {"window_start": "07:00:00.5"},  # sub-second precision
        {"tenant_id": str(uuid.uuid4())},  # unknown field
    ],
)
def test_invalid_schedules_are_rejected(override):
    with pytest.raises(ValidationError):
        ScheduleIn(**_sched(**override))


def _habit(**over):
    body = {"name": "Read", "schedule": _sched()}
    body.update(over)
    return body


def test_valid_habit_defaults():
    habit = HabitCreate(**_habit())
    assert (habit.unit, habit.target_value, habit.integration_metric) == ("times", Decimal(1), None)


@pytest.mark.parametrize(
    "override",
    [
        {"target_value": "0"},
        {"target_value": "-1"},
        {"target_value": "1000000.001"},
        {"target_value": "1.2345"},  # more than three decimals
        {"target_value": "abc"},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 81},
        {"name": "bad\x07name"},
        {"unit": ""},
        {"unit": "u" * 21},
        {"description": "d" * 501},
        {"integration_metric": "heart_rate"},
        {"user_id": str(uuid.uuid4())},
        {"tenant_id": str(uuid.uuid4())},
    ],
)
def test_invalid_habits_are_rejected(override):
    with pytest.raises(ValidationError):
        HabitCreate(**_habit(**override))


def test_habit_patch_rules():
    assert HabitPatch(name="New").name == "New"
    assert HabitPatch(description=None).description is None  # explicit null clears it
    for bad in ({}, {"name": None}, {"unit": None}, {"target_value": "3"}, {"status": "ARCHIVED"}):
        with pytest.raises(ValidationError):
            HabitPatch(**bad)


def test_log_rules():
    assert LogCreate().value is None
    assert LogCreate(value="2.5").value == Decimal("2.5")
    for bad in (
        {"value": "0"},
        {"value": "-3"},
        {"value": "1.2345"},
        {"logged_at": "2026-12-05T10:00:00"},  # naive timestamp: a timezone is required
        {"note": "n" * 501},
        {"user_id": str(uuid.uuid4())},
    ):
        with pytest.raises(ValidationError):
            LogCreate(**bad)


# ---- event contracts ---------------------------------------------------------------------------------------
def test_every_event_type_has_a_schema_and_validates_a_sample():
    assert set(json_schemas()) == set(EVENT_TYPES)
    row = {
        "event_type": "activity.occurrence.completed",
        "event_id": uuid.uuid4(),
        "schema_version": 1,
        "tenant_id": uuid.uuid4(),
        "correlation_id": "c-1",
        "occurred_at": utc(2026, 12, 5, 10, 0),
        "payload": {
            "occurrence_id": str(uuid.uuid4()), "habit_id": str(uuid.uuid4()),
            "user_id": str(uuid.uuid4()), "local_date": "2026-12-05", "status": "DONE",
            "previous_status": "OPEN", "progress_value": "1.000", "target_value": "1.000",
            "state_version": 2, "completed_at": "2026-12-05T10:00:00+00:00",
            "closes_at": "2026-12-05T23:00:00+00:00", "late": False, "cause": "MANUAL_LOG",
        },
    }  # fmt: skip
    assert validate_event(row).type == "activity.occurrence.completed"
    row["payload"]["jwt"] = (
        "eyJ..."  # unexpected (possibly sensitive) fields are rejected by the contract
    )
    with pytest.raises(ValidationError):
        validate_event(row)
