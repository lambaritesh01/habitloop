"""Pure rule tests: eligibility, R1/R2/R3 thresholds exactly on their boundaries, tie-breaks, priority, explanations.

Every boundary case sits exactly ON the approved threshold (40 %, 50 %, 20 pp, 4 occurrences, 60 %, 90 %, 6 DONE) and one
unit beside it, to prove the integer comparisons are exact (no floating-point rounding decides a threshold).
"""

from __future__ import annotations

from datetime import date, time
from fractions import Fraction

from hl_recommendation import rules
from hl_recommendation.rules import Candidate, RuleInput, ScheduleView

D = date(2026, 12, 29)


def sched(freq="WEEKLY_DAYS", days=(1, 2, 3, 4, 5), start="07:00", end="21:00") -> ScheduleView:
    weekdays = (1, 2, 3, 4, 5, 6, 7) if freq == "DAILY" else tuple(days)
    return ScheduleView(
        "11111111-1111-1111-1111-111111111111", 1, freq, weekdays, time.fromisoformat(start), time.fromisoformat(end), "Europe/Berlin"
    )  # fmt: skip


def buckets(**by_index: int) -> tuple[int, ...]:
    out = [0] * 12
    for key, n in by_index.items():
        out[int(key[1:])] = n
    return tuple(out)


def inp(
    schedule=None, closed=20, done=14, c21=21, d21=15, d7=4, weekdays=None, bucket_counts=None
) -> RuleInput:
    bc = bucket_counts if bucket_counts is not None else buckets(b3=3, b4=3, b5=3, b6=3, b7=2)
    return RuleInput(
        schedule=schedule or sched(),
        observation_from=D,
        observation_to=D,
        closed=closed,
        done=done,
        last21_closed=c21,
        last21_done=d21,
        last7_done=d7,
        weekdays=weekdays or {},
        bucket_counts=bc,
        sample_size=sum(bc),
    )  # fmt: skip


# ---- eligibility ----------------------------------------------------------------------------------
def test_eligibility_needs_14_closed_and_8_done_exactly():
    assert not rules.eligibility(inp(closed=13, done=13)).eligible
    assert not rules.eligibility(inp(closed=14, done=7)).eligible
    assert rules.eligibility(inp(closed=14, done=8)).eligible
    assert not rules.eligibility(inp(closed=0, done=0)).eligible


def test_ineligible_history_yields_no_candidates_even_if_a_rule_pattern_holds():
    data = inp(closed=13, done=8, bucket_counts=buckets(b9=8))
    gate, found, chosen = rules.evaluate(data, "h")
    assert not gate.eligible and found == [] and chosen is None


# ---- R1 timing ------------------------------------------------------------------------------------
def test_r1_fires_at_the_20_point_difference_boundary():
    data = inp(bucket_counts=buckets(b9=6, b3=4))  # 60 % vs 40 %: difference exactly 20 pp
    c = rules.rule_r1(data)
    assert c is not None and c.proposed["window_start"] == "18:00:00"
    assert (
        rules.rule_r1(inp(bucket_counts=buckets(b9=5, b3=4, b5=1))) is None
    )  # 50 % vs 40 %: only 10 pp


def test_r1_best_bucket_must_hold_at_least_40_percent():
    assert rules.rule_r1(inp(bucket_counts=buckets(b9=4, b5=3, b6=3))) is not None  # exactly 40 %
    assert (
        rules.rule_r1(inp(bucket_counts=buckets(b9=3, b5=3, b6=2, b7=2))) is None
    )  # 3 of 10 = 30 %


def test_r1_current_bucket_must_be_below_50_percent():
    # the current bucket holds exactly 50 %: neither the share (>= 50 %) nor, here, a better bucket exists
    assert rules.rule_r1(inp(bucket_counts=buckets(b3=5, b9=5))) is None
    c = rules.rule_r1(inp(bucket_counts=buckets(b3=4, b9=6)))
    assert c is not None and c.evidence["current_bucket"]["share_pct"] == 40.0


def test_r1_tie_between_equal_buckets_prefers_the_one_nearest_the_target_time():
    data = inp(
        bucket_counts=buckets(b3=2, b5=4, b9=4)
    )  # target 07:00: bucket 5 (11:00) is nearer than 9 (19:00)
    c = rules.rule_r1(data)
    assert c is not None and c.proposed["window_start"] == "10:00:00"


def test_r1_equidistant_tie_prefers_the_earlier_bucket():
    data = inp(
        schedule=sched(start="13:00"), bucket_counts=buckets(b1=2, b5=4, b7=4)
    )  # 11:00 and 15:00 are 2 h away
    c = rules.rule_r1(data)
    assert c is not None and c.proposed["window_start"] == "10:00:00"


def test_r1_never_crosses_the_local_day_boundary():
    c = rules.rule_r1(inp(bucket_counts=buckets(b11=8, b3=2)))
    assert c is not None
    assert (c.proposed["window_start"], c.proposed["window_end"]) == ("22:00:00", "23:59:00")


def test_r1_keeps_the_window_end_when_it_covers_the_bucket_and_extends_it_otherwise():
    keep = rules.rule_r1(inp(bucket_counts=buckets(b9=7, b3=3)))
    assert keep is not None and keep.proposed["window_end"] == "21:00:00"
    short = rules.rule_r1(
        inp(schedule=sched(start="07:00", end="09:00"), bucket_counts=buckets(b9=7, b3=3))
    )
    assert short is not None and (short.proposed["window_start"], short.proposed["window_end"]) == (
        "18:00:00",
        "20:00:00",
    )


def test_r1_does_not_change_weekdays_or_zone_and_is_never_unchanged():
    c = rules.rule_r1(inp(bucket_counts=buckets(b9=7, b3=3)))
    assert c is not None
    assert c.proposed["weekdays"] == [1, 2, 3, 4, 5] and c.proposed["timezone"] == "Europe/Berlin"
    assert c.proposed != sched().as_dict()
    assert rules.rule_r1(inp(bucket_counts=buckets(b3=9))) is None  # already in the best bucket


def test_r1_needs_a_minimum_of_eight_timed_completions():
    assert rules.rule_r1(inp(bucket_counts=buckets(b9=7))) is None


def test_r1_explanation_reports_the_observed_counts_and_percentages():
    c = rules.rule_r1(inp(bucket_counts=buckets(b9=7, b3=3)))
    assert c is not None
    assert "7 of your 10 completions (70.0%)" in c.explanation and "only 3 (30.0%)" in c.explanation
    assert c.evidence["difference_pp"] == 40.0 and c.evidence["best_bucket"]["count"] == 7


# ---- R2 frequency reduction -----------------------------------------------------------------------
def r2_input(**over) -> RuleInput:
    weekdays = {1: (4, 4), 2: (4, 1), 3: (4, 4), 4: (4, 4), 5: (4, 3)}
    return inp(closed=20, done=16, weekdays=over.pop("weekdays", weekdays), **over)


def test_r2_removes_the_weak_weekday_and_explains_with_real_numbers():
    c = rules.rule_r2(r2_input())
    assert (
        c is not None
        and c.proposed["weekdays"] == [1, 3, 4, 5]
        and c.proposed["frequency"] == "WEEKLY_DAYS"
    )
    assert (
        "1 of 4 scheduled Tuesdays (25.0%)" in c.explanation
        and "80.0% overall (16 of 20)" in c.explanation
    )


def test_r2_weekday_rate_must_be_strictly_below_40_percent():
    assert (
        rules.rule_r2(r2_input(weekdays={1: (5, 2), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (3, 3)}))
        is None
    )  # 40 %
    assert (
        rules.rule_r2(r2_input(weekdays={1: (5, 1), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (3, 3)}))
        is not None
    )  # 20 %


def test_r2_needs_at_least_four_closed_occurrences():
    assert (
        rules.rule_r2(r2_input(weekdays={1: (3, 0), 2: (4, 4), 3: (4, 4), 4: (5, 5), 5: (4, 4)}))
        is None
    )
    assert (
        rules.rule_r2(r2_input(weekdays={1: (4, 0), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (4, 4)}))
        is not None
    )


def test_r2_overall_rate_must_be_at_least_60_percent():
    weak = {1: (4, 0), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (4, 0)}
    assert rules.rule_r2(inp(closed=20, done=12, weekdays=weak)) is not None  # exactly 60 %
    assert rules.rule_r2(inp(closed=20, done=11, weekdays=weak)) is None  # 55 %


def test_r2_picks_the_lowest_rate_then_more_closed_then_the_earlier_weekday():
    low = {
        1: (4, 1),
        2: (8, 2),
        3: (4, 4),
        4: (4, 4),
        5: (4, 4),
    }  # 25 % both: Tuesday has more closed
    c = rules.rule_r2(inp(closed=24, done=20, weekdays=low))
    assert c is not None and c.evidence["weekday"] == 2
    tie = {1: (4, 1), 2: (4, 1), 3: (4, 4), 4: (4, 4), 5: (4, 4)}  # identical: the earlier weekday
    c = rules.rule_r2(inp(closed=20, done=14, weekdays=tie))
    assert c is not None and c.evidence["weekday"] == 1
    assert (
        rules.rule_r2(
            inp(
                closed=20, done=15, weekdays={1: (4, 1), 2: (4, 0), 3: (4, 4), 4: (4, 4), 5: (4, 4)}
            )
        ).evidence["weekday"]
        == 2
    )  # type: ignore[union-attr]


def test_r2_never_removes_the_last_scheduled_weekday():
    assert (
        rules.rule_r2(inp(schedule=sched(days=(3,)), closed=20, done=15, weekdays={3: (20, 15)}))
        is None
    )
    one_left = inp(
        schedule=sched(days=(2, 3)), closed=20, done=14, weekdays={2: (10, 2), 3: (10, 8)}
    )
    c = rules.rule_r2(one_left)
    assert c is not None and c.proposed["weekdays"] == [3]  # two days -> one is allowed


def test_r2_converts_daily_to_weekly_days_and_ignores_unscheduled_weekdays():
    weekdays = dict.fromkeys(range(1, 8), (4, 4))
    weekdays[6] = (4, 1)
    c = rules.rule_r2(inp(schedule=sched("DAILY"), closed=28, done=25, weekdays=weekdays))
    assert (
        c is not None
        and c.proposed["frequency"] == "WEEKLY_DAYS"
        and c.proposed["weekdays"] == [1, 2, 3, 4, 5, 7]
    )
    # a poor weekday that is not scheduled is never recommended for removal
    only = {1: (4, 4), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (4, 4), 6: (6, 0)}
    assert rules.rule_r2(inp(closed=20, done=20, weekdays=only)) is None


# ---- R3 frequency increase ------------------------------------------------------------------------
def r3_input(**over) -> RuleInput:
    weekdays = {1: (4, 4), 2: (4, 4), 3: (4, 4), 4: (4, 3), 5: (4, 4), 6: (4, 4)}
    return inp(
        schedule=over.pop("schedule", sched(days=(1, 2, 3, 4, 5, 6))),
        closed=over.pop("closed", 24),
        done=over.pop("done", 23),
        c21=over.pop("c21", 18),
        d21=over.pop("d21", 17),
        d7=over.pop("d7", 6),
        weekdays=over.pop("weekdays", weekdays),
    )


def test_r3_six_scheduled_days_become_daily():
    c = rules.rule_r3(r3_input())
    assert (
        c is not None
        and c.proposed["frequency"] == "DAILY"
        and c.proposed["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    )
    assert (
        c.evidence["added_weekday"] == 7 and c.evidence["best_weekday"] == 1
    )  # best rate 100 %, more closed, lower weekday
    assert (
        "17 of 18 occurrences (94.4%)" in c.explanation and "6 in the last 7 days" in c.explanation
    )


def test_r3_requires_90_percent_over_21_days_exactly():
    assert rules.rule_r3(r3_input(c21=20, d21=18)) is not None  # exactly 90 %
    assert rules.rule_r3(r3_input(c21=20, d21=17)) is None  # 85 %
    assert rules.rule_r3(r3_input(c21=0, d21=0)) is None


def test_r3_requires_six_done_in_the_last_seven_days():
    assert rules.rule_r3(r3_input(d7=6)) is not None
    assert rules.rule_r3(r3_input(d7=5)) is None


def test_r3_selects_the_next_available_unscheduled_weekday_after_the_best_one_and_wraps():
    five = sched(days=(2, 3, 4, 6, 7))
    skip = r3_input(schedule=five, weekdays={2: (4, 4), 3: (4, 3), 4: (4, 3), 6: (4, 3), 7: (4, 3)})
    c = rules.rule_r3(skip)
    assert (
        c is not None and c.evidence["best_weekday"] == 2 and c.evidence["added_weekday"] == 5
    )  # 3 and 4 are taken
    assert c.proposed["frequency"] == "WEEKLY_DAYS" and c.proposed["weekdays"] == [2, 3, 4, 5, 6, 7]
    wrap = r3_input(
        schedule=sched(days=(1, 5, 6, 7)), weekdays={1: (4, 3), 5: (4, 3), 6: (4, 3), 7: (4, 4)}
    )
    c = rules.rule_r3(wrap)
    assert (
        c is not None and c.evidence["best_weekday"] == 7 and c.evidence["added_weekday"] == 2
    )  # Sunday -> Monday is taken


def test_r3_never_applies_to_a_daily_schedule():
    assert (
        rules.rule_r3(
            r3_input(schedule=sched("DAILY"), weekdays=dict.fromkeys(range(1, 8), (4, 4)))
        )
        is None
    )


def test_r3_best_weekday_ties_prefer_more_closed_then_the_lower_weekday():
    tie = {1: (4, 4), 2: (5, 5), 3: (5, 5), 4: (4, 3), 5: (4, 3), 6: (4, 3)}
    c = rules.rule_r3(r3_input(weekdays=tie))
    assert (
        c is not None and c.evidence["best_weekday"] == 2
    )  # 100 % ties; Tuesday/Wednesday have more closed; the lower wins


# ---- selection ------------------------------------------------------------------------------------
def test_when_several_rules_qualify_the_highest_confidence_wins():
    weekdays = {1: (4, 4), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (4, 0)}
    both = inp(closed=20, done=14, weekdays=weekdays, bucket_counts=buckets(b9=10, b3=4))
    gate, found, chosen = rules.evaluate(both, "h")
    assert gate.eligible and {c.rule for c in found} == {"R1", "R2"}
    assert chosen is not None and chosen.rule == "R2"  # margin 70 pp beats R1's 43 pp
    assert chosen.fingerprint and len(chosen.fingerprint) == 64


def test_equal_confidence_falls_back_to_the_fixed_order_r1_r2_r3():
    base = {
        "type": "t",
        "proposed": {},
        "evidence": {},
        "explanation": "x",
        "delta_pp": Fraction(10),
        "confidence": Fraction(3, 4),
    }
    ordered = sorted(
        [Candidate("R3", **base), Candidate("R1", **base), Candidate("R2", **base)],
        key=Candidate.priority_key,
    )  # type: ignore[arg-type]
    assert [c.rule for c in ordered] == ["R1", "R2", "R3"]


def test_no_qualifying_rule_returns_none():
    gate, found, chosen = rules.evaluate(inp(weekdays={1: (4, 4)}), "h")
    assert gate.eligible and found == [] and chosen is None


def test_the_fingerprint_is_stable_and_changes_with_the_schedule_version_or_proposal():
    a = rules.fingerprint("h", 1, "R1", {"window_start": "18:00:00"})
    assert a == rules.fingerprint("h", 1, "R1", {"window_start": "18:00:00"})
    assert a != rules.fingerprint("h", 2, "R1", {"window_start": "18:00:00"})
    assert a != rules.fingerprint("h", 1, "R1", {"window_start": "19:00:00"})
    assert a != rules.fingerprint("h2", 1, "R1", {"window_start": "18:00:00"})


def test_the_rules_are_deterministic_for_identical_input():
    data = inp(
        closed=20,
        done=14,
        weekdays={1: (4, 4), 2: (4, 4), 3: (4, 4), 4: (4, 4), 5: (4, 0)},
        bucket_counts=buckets(b9=10, b3=4),
    )
    first = rules.evaluate(data, "h")
    assert all(rules.evaluate(data, "h") == first for _ in range(5))
