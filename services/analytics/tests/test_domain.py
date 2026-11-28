"""Pure analytics maths (ADR-016): exact formulas, null behaviour, streak rules, ISO-week and time-zone boundaries."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from hl_analytics import domain
from hl_analytics.domain import DONE, MISSED, Fact

TODAY = date(2026, 12, 9)  # Wednesday, ISO week 2026-W50


def f(
    day: date | int,
    status: str = DONE,
    hour: int = 9,
    tz: str | None = "Europe/Berlin",
    sv: str | None = "v1",
) -> Fact:
    d = TODAY - timedelta(days=day) if isinstance(day, int) else day
    completed = None
    if status == DONE and tz:
        from zoneinfo import ZoneInfo

        completed = datetime(d.year, d.month, d.day, hour, 30, tzinfo=ZoneInfo(tz)).astimezone(UTC)
    return Fact(d, status, completed, tz, sv)


# ---- completion rate ------------------------------------------------------------------------------------------------------------
def test_completion_rate_is_done_over_closed_as_a_fraction() -> None:
    facts = [f(1), f(2), f(3), f(4, MISSED)]
    assert domain.completion_rate(facts) == 0.75
    assert domain.counts(facts) == {"closed": 4, "done": 3, "missed": 1, "rate": 0.75}


def test_completion_rate_is_null_without_closed_occurrences_and_rounds_to_four_decimals() -> None:
    assert domain.completion_rate([]) is None
    assert domain.completion_rate([f(1), f(2, MISSED), f(3, MISSED)]) == 0.3333


# ---- weighted consistency -----------------------------------------------------------------------------------------------------
def test_consistency_applies_the_exact_weighted_formula() -> None:
    # recent14 = [today-13, today]: 7 closed, 5 DONE;  older14 = [today-27, today-14]: 6 closed, 2 DONE
    facts = [f(i) for i in (0, 1, 2, 3, 4)] + [f(i, MISSED) for i in (5, 6)]
    facts += [f(i) for i in (14, 15)] + [f(i, MISSED) for i in (16, 17, 18, 19)]
    expected = 100 * (5 + 0.5 * 2) / (7 + 0.5 * 6)
    assert domain.consistency_score(facts, TODAY) == round(expected, 2) == 60.0


def test_consistency_window_boundaries_are_inclusive_and_exact() -> None:
    inside_recent = f(13, MISSED)  # today-13 is the OLDEST day of recent14
    first_older = f(14)  # today-14 is the NEWEST day of older14
    last_older = f(27)  # today-27 is the OLDEST day of older14
    outside = f(28)  # today-28 is outside the window
    assert domain.consistency_score([inside_recent], TODAY) == 0.0
    assert domain.consistency_score([first_older], TODAY) == 100.0
    # one recent MISSED and one older DONE: 100 * (0 + 0.5) / (1 + 0.5)
    assert domain.consistency_score([inside_recent, last_older], TODAY) == pytest.approx(
        33.33, abs=0.01
    )
    assert (
        domain.consistency_score([outside], TODAY) is None
    )  # nothing inside the window -> null, not zero


def test_consistency_is_null_when_the_denominator_is_zero_and_ignores_future_days() -> None:
    assert domain.consistency_score([], TODAY) is None
    assert (
        domain.consistency_score([f(-1)], TODAY) is None
    )  # a fact dated tomorrow is not inside [today-27, today]


def test_older_days_count_half_so_an_old_miss_hurts_less_than_a_recent_one() -> None:
    recent_miss = [f(0), f(1), f(2, MISSED)]
    older_miss = [f(0), f(1), f(20, MISSED)]
    assert domain.consistency_score(older_miss, TODAY) > domain.consistency_score(
        recent_miss, TODAY
    )  # type: ignore[operator]


# ---- streaks ---------------------------------------------------------------------------------------------------------------------
def test_streak_counts_consecutive_scheduled_done_occurrences_and_a_miss_breaks_it() -> None:
    facts = [f(6), f(5), f(4, MISSED), f(3), f(2), f(1)]
    s = domain.streaks(facts)
    assert (s["current"], s["longest"], s["last_done_date"]) == (3, 3, TODAY - timedelta(days=1))
    assert domain.streaks([f(3), f(2), f(1, MISSED)])["current"] == 0


def test_unscheduled_days_do_not_break_a_streak() -> None:
    # a Mon/Wed/Fri habit: facts exist only on scheduled days; the days between are simply absent
    monday, wednesday, friday = date(2026, 11, 30), date(2026, 12, 2), date(2026, 12, 4)
    assert domain.streaks([f(monday), f(wednesday), f(friday)])["current"] == 3


def test_open_and_future_occurrences_are_not_facts_so_they_cannot_break_or_extend_a_streak() -> (
    None
):
    closed = [f(3), f(2), f(1)]  # today's occurrence is still OPEN: absent
    assert domain.streaks(closed)["current"] == 3
    assert domain.counts(closed)["closed"] == 3


def test_longest_streak_is_retained_after_a_miss() -> None:
    facts = [f(9), f(8), f(7), f(6), f(5, MISSED), f(4), f(3)]
    s = domain.streaks(facts)
    assert (s["current"], s["longest"]) == (2, 4)


def test_a_late_correction_missed_to_done_updates_the_streak() -> None:
    before = [f(3), f(2, MISSED), f(1)]
    after = [f(3), f(2, DONE), f(1)]  # the same occurrence, state_version bumped to DONE
    assert domain.streaks(before)["current"] == 1 and domain.streaks(after)["current"] == 3
    assert domain.completion_rate(before) < domain.completion_rate(after)  # type: ignore[operator]


# ---- eight ISO-week trend ------------------------------------------------------------------------------------------------------
def test_trend_has_eight_iso_weeks_oldest_first_with_null_gaps() -> None:
    facts = [f(0), f(1, MISSED), f(8)]  # this week (Mon 7 Dec..), previous week (Mon 30 Nov..)
    t = domain.trend(facts, TODAY)
    assert [w["iso_week"] for w in t] == [f"2026-W{n}" for n in range(43, 51)]
    assert t[-1]["rate"] == 0.5 and t[-1]["closed"] == 2  # W50: Tue 8 Dec MISSED, Wed 9 Dec DONE
    assert t[-2]["rate"] == 1.0  # W49
    assert all(w["rate"] is None and w["closed"] == 0 for w in t[:-2])  # gaps are null, never zero


def test_trend_week_boundaries_follow_monday_to_sunday_and_the_iso_year() -> None:
    sunday, monday = date(2026, 12, 6), date(2026, 12, 7)
    t = domain.trend([f(sunday), f(monday, MISSED)], TODAY)
    assert (t[-2]["iso_week"], t[-2]["done"]) == ("2026-W49", 1) and (
        t[-1]["iso_week"],
        t[-1]["missed"],
    ) == ("2026-W50", 1)
    assert (
        domain.iso_week_label(date(2027, 1, 1)) == "2026-W53"
    )  # ISO week-year differs from the calendar year
    assert domain.iso_week_label(date(2024, 12, 30)) == "2025-W01"
    new_year = domain.trend([], date(2027, 1, 4))
    assert [w["iso_week"] for w in new_year][-3:] == ["2026-W52", "2026-W53", "2027-W01"]


# ---- timing, time zones, schedule history --------------------------------------------------------------------------------------
def test_timing_buckets_use_the_local_hour_of_the_actual_completion() -> None:
    facts = [f(1, hour=18), f(2, hour=19), f(3, hour=7), f(4, MISSED)]
    p = domain.timing(facts, TODAY - timedelta(days=28), TODAY - timedelta(days=1))
    buckets = {b["bucket"]: b["done"] for b in p["bucket_counts"]}
    assert buckets[9] == 2 and buckets[3] == 1 and sum(buckets.values()) == 3 == p["sample_size"]
    assert sorted(c["local_minute"] for c in p["completions"]) == [
        7 * 60 + 30,
        18 * 60 + 30,
        19 * 60 + 30,
    ]


def test_local_time_uses_each_occurrences_own_zone_across_dst_and_zone_changes() -> None:
    summer = Fact(
        date(2026, 7, 1), DONE, datetime(2026, 7, 1, 16, 30, tzinfo=UTC), "Europe/Berlin", "v1"
    )  # UTC+2
    winter = Fact(
        date(2026, 12, 1), DONE, datetime(2026, 12, 1, 17, 30, tzinfo=UTC), "Europe/Berlin", "v1"
    )  # UTC+1
    moved = Fact(
        date(2026, 12, 2), DONE, datetime(2026, 12, 2, 17, 30, tzinfo=UTC), "Asia/Tokyo", "v2"
    )  # a LATER schedule version
    assert domain.local_minute(summer) == domain.local_minute(winter) == 18 * 60 + 30
    assert (
        domain.local_minute(moved) == 2 * 60 + 30
    )  # Tokyo is UTC+9: history is interpreted per its own version, never the current zone


def test_a_done_fact_without_a_zone_has_no_invented_timing() -> None:
    gap = Fact(TODAY, DONE, datetime(2026, 12, 9, 10, 0, tzinfo=UTC), None, None)
    assert domain.local_minute(gap) is None
    assert domain.timing([gap], TODAY, TODAY)["sample_size"] == 0


def test_weekday_stats_cover_all_seven_iso_weekdays() -> None:
    facts = [
        f(7),
        f(14),
        f(21, MISSED),
        f(1, MISSED),
    ]  # Wednesdays: DONE, DONE, MISSED; Tuesday MISSED
    stats = {
        w["iso_weekday"]: w
        for w in domain.weekday_stats(facts, TODAY - timedelta(days=28), TODAY - timedelta(days=1))
    }
    assert (
        len(stats) == 7
        and stats[3]["closed"] == 3
        and stats[3]["done"] == 2
        and stats[2]["rate"] == 0.0
    )
    assert stats[1]["rate"] is None and stats[1]["closed"] == 0


def test_the_recommendation_window_is_today_minus_28_to_today_minus_1() -> None:
    assert domain.recommendation_window(TODAY) == (date(2026, 11, 11), date(2026, 12, 8))


def test_summary_is_deterministic_for_the_same_facts_and_date() -> None:
    facts = [f(i) for i in range(1, 10)] + [f(10, MISSED)]
    assert domain.summary(facts, TODAY) == domain.summary(list(reversed(facts)), TODAY)
