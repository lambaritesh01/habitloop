"""Deterministic recommendation rules R1, R2, R3 (approved ADR-016 section 3.5). No I/O, no clock.

Every threshold comparison uses INTEGER cross-multiplication (``Fraction`` for ordering), never a
rounded float, so a value exactly on a boundary behaves exactly as the approved text says
(``>= 40%`` is ``5 * n >= 2 * N``). All inputs come from the Analytics ``recommendation-input``
contract (its ``version_scoped`` block: only occurrences of the CURRENT schedule version) and the
authoritative schedule; nothing is invented.

Conventions fixed by this implementation (ADR-024):
* Activity has no separate target time: the *target time* of a schedule is its ``window_start``.
* R1 proposes moving the window to start at the first hour of the best two-hour bucket; the
  window end is kept when it still covers the bucket, otherwise it becomes start + 2 h, and is
  never later than 23:59 (a window never crosses the local-day boundary).
* Priority when several rules qualify: highest confidence, ties R1 then R2 then R3.
* ``confidence = min(1, closed / 28) * (delta_pp / 100 + 0.5)`` where ``delta_pp`` is the rule's
  margin in percentage points (R1: best share - current share; R2: overall rate - weekday rate;
  R3: 21-day rate - 90).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, time
from fractions import Fraction
from typing import Any

ALGORITHM_VERSION = "adr016-r1r2r3-v1"
MIN_CLOSED = 14
MIN_DONE = 8
ALL_WEEKDAYS = (1, 2, 3, 4, 5, 6, 7)
BUCKET_MINUTES = 120
LAST_MINUTE_OF_DAY = 23 * 60 + 59
PRIORITY = {"R1": 0, "R2": 1, "R3": 2}
TYPES = {"R1": "TIMING_SHIFT", "R2": "FREQUENCY_REDUCTION", "R3": "FREQUENCY_INCREASE"}
WEEKDAY_NAMES = {
    1: "Monday",
    2: "Tuesday",
    3: "Wednesday",
    4: "Thursday",
    5: "Friday",
    6: "Saturday",
    7: "Sunday",
}


@dataclass(frozen=True)
class ScheduleView:
    schedule_version_id: str
    version_number: int
    frequency: str  # DAILY | WEEKLY_DAYS
    weekdays: tuple[int, ...]
    window_start: time
    window_end: time
    timezone: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "frequency": self.frequency,
            "weekdays": list(self.weekdays),
            "window_start": self.window_start.strftime("%H:%M:%S"),
            "window_end": self.window_end.strftime("%H:%M:%S"),
            "timezone": self.timezone,
        }


@dataclass(frozen=True)
class RuleInput:
    schedule: ScheduleView
    observation_from: date
    observation_to: date
    closed: int
    done: int
    last21_closed: int
    last21_done: int
    last7_done: int
    weekdays: dict[int, tuple[int, int]]  # iso weekday -> (closed, done)
    bucket_counts: tuple[int, ...]  # twelve two-hour buckets of DONE completions
    sample_size: int  # DONE occurrences with a known completion time

    @property
    def completions(self) -> int:
        return sum(self.bucket_counts)


@dataclass(frozen=True)
class Candidate:
    rule: str
    type: str
    proposed: dict[str, Any]
    evidence: dict[str, Any]
    explanation: str
    delta_pp: Fraction
    confidence: Fraction
    fingerprint: str = field(default="")

    def priority_key(self) -> tuple[Fraction, int]:
        return (-self.confidence, PRIORITY[self.rule])


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    closed: int
    done: int
    needs_closed: int = MIN_CLOSED
    needs_done: int = MIN_DONE


def eligibility(data: RuleInput) -> Eligibility:
    """>= 14 closed AND >= 8 DONE in [today-28, today-1] under the current schedule version."""
    return Eligibility(data.closed >= MIN_CLOSED and data.done >= MIN_DONE, data.closed, data.done)


def pct(numerator: int, denominator: int) -> float:
    """Display percentage (one decimal). Never used for a threshold decision."""
    return round(100 * numerator / denominator, 1) if denominator else 0.0


def _confidence(closed: int, delta_pp: Fraction) -> Fraction:
    return min(Fraction(1), Fraction(closed, 28)) * (delta_pp / 100 + Fraction(1, 2))


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fingerprint(habit_id: str, source_version: int, rule: str, proposed: dict[str, Any]) -> str:
    """Stable identity of a proposal: same habit + schedule version + rule + proposed schedule."""
    blob = json.dumps([habit_id, source_version, rule, proposed], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


# ---- R1 timing ---------------------------------------------------------------------------
def rule_r1(data: RuleInput) -> Candidate | None:
    total = data.completions
    if total < MIN_DONE:
        return None
    counts = data.bucket_counts
    target = _minutes(data.schedule.window_start)
    current_bucket = target // BUCKET_MINUTES
    # best bucket: largest count; ties -> centre nearest the target time; then the earlier bucket
    best = min(
        range(12),
        key=lambda b: (-counts[b], abs(b * BUCKET_MINUTES + BUCKET_MINUTES // 2 - target), b),
    )
    n_best, n_cur = counts[best], counts[current_bucket]
    if not (5 * n_best >= 2 * total and 2 * n_cur < total and 5 * (n_best - n_cur) >= total):
        return None
    new_start = best * BUCKET_MINUTES
    end = _minutes(data.schedule.window_end)
    new_end = min(
        end if end >= new_start + BUCKET_MINUTES else new_start + BUCKET_MINUTES, LAST_MINUTE_OF_DAY
    )
    if new_end <= new_start or new_start == target:
        return None  # meaningless or unchanged
    proposed = {
        **data.schedule.as_dict(),
        "window_start": f"{_hhmm(new_start)}:00",
        "window_end": f"{_hhmm(new_end)}:00",
    }
    delta = Fraction(100 * (n_best - n_cur), total)
    evidence = {
        "rule": "R1",
        "completions": total,
        "best_bucket": {
            "start": _hhmm(new_start),
            "end": _hhmm(new_start + BUCKET_MINUTES),
            "count": n_best,
            "share_pct": pct(n_best, total),
        },
        "current_bucket": {
            "start": _hhmm(current_bucket * BUCKET_MINUTES),
            "end": _hhmm(current_bucket * BUCKET_MINUTES + BUCKET_MINUTES),
            "count": n_cur,
            "share_pct": pct(n_cur, total),
        },
        "difference_pp": pct(n_best - n_cur, total),
        "target_time": _hhmm(target),
        "bucket_counts": list(counts),
    }
    text = (
        f"{n_best} of your {total} completions ({pct(n_best, total)}%) happened between "
        f"{_hhmm(new_start)} and {_hhmm(new_start + BUCKET_MINUTES)}, but only {n_cur} "
        f"({pct(n_cur, total)}%) fall in the {_hhmm(current_bucket * BUCKET_MINUTES)}-"
        f"{_hhmm(current_bucket * BUCKET_MINUTES + BUCKET_MINUTES)} slot your schedule starts in. "
        f"Move the start of the window from {_hhmm(target)} to {_hhmm(new_start)}."
    )
    return Candidate(
        "R1", TYPES["R1"], proposed, evidence, text, delta, _confidence(data.closed, delta)
    )


# ---- R2 frequency reduction ---------------------------------------------------------------
def _scheduled(schedule: ScheduleView) -> tuple[int, ...]:
    return ALL_WEEKDAYS if schedule.frequency == "DAILY" else tuple(sorted(schedule.weekdays))


def rule_r2(data: RuleInput) -> Candidate | None:
    scheduled = _scheduled(data.schedule)
    if len(scheduled) < 2 or 5 * data.done < 3 * data.closed or data.closed == 0:
        return None  # never remove the final weekday; overall rate must be >= 60%
    eligible = []
    for day in scheduled:
        closed, done = data.weekdays.get(day, (0, 0))
        if closed >= 4 and 5 * done < 2 * closed:
            eligible.append((Fraction(done, closed), -closed, day, closed, done))
    if not eligible:
        return None
    rate, _, day, closed, done = min(
        eligible
    )  # lowest rate; then more closed; then earlier weekday
    remaining = tuple(d for d in scheduled if d != day)
    proposed = {**data.schedule.as_dict(), "frequency": "WEEKLY_DAYS", "weekdays": list(remaining)}
    delta = Fraction(100 * data.done, data.closed) - rate * 100
    evidence = {
        "rule": "R2",
        "weekday": day,
        "weekday_name": WEEKDAY_NAMES[day],
        "weekday_closed": closed,
        "weekday_done": done,
        "weekday_rate_pct": pct(done, closed),
        "overall_closed": data.closed,
        "overall_done": data.done,
        "overall_rate_pct": pct(data.done, data.closed),
    }
    text = (
        f"You completed {done} of {closed} scheduled {WEEKDAY_NAMES[day]}s ({pct(done, closed)}%) "
        f"while completing {pct(data.done, data.closed)}% overall ({data.done} of {data.closed}). "
        f"Remove {WEEKDAY_NAMES[day]} from the schedule."
    )
    return Candidate(
        "R2", TYPES["R2"], proposed, evidence, text, delta, _confidence(data.closed, delta)
    )


# ---- R3 frequency increase ----------------------------------------------------------------
def rule_r3(data: RuleInput) -> Candidate | None:
    scheduled = _scheduled(data.schedule)
    if data.schedule.frequency == "DAILY" or len(scheduled) >= 7:
        return None
    if data.last21_closed == 0 or 10 * data.last21_done < 9 * data.last21_closed:
        return None
    if data.last7_done < 6:
        return None
    ranked = []
    for day in scheduled:
        closed, done = data.weekdays.get(day, (0, 0))
        if closed > 0:
            ranked.append((-Fraction(done, closed), -closed, day, closed, done))
    if not ranked:
        return None
    _, _, best, best_closed, best_done = min(
        ranked
    )  # best rate; then more closed; then lower weekday
    new_day = next(d for d in ((best - 1 + k) % 7 + 1 for k in range(1, 8)) if d not in scheduled)
    weekdays = tuple(sorted((*scheduled, new_day)))
    daily = weekdays == ALL_WEEKDAYS
    proposed = {
        **data.schedule.as_dict(),
        "frequency": "DAILY" if daily else "WEEKLY_DAYS",
        "weekdays": list(weekdays),
    }
    delta = Fraction(100 * data.last21_done, data.last21_closed) - 90
    evidence = {
        "rule": "R3",
        "last21_closed": data.last21_closed,
        "last21_done": data.last21_done,
        "last21_rate_pct": pct(data.last21_done, data.last21_closed),
        "last7_done": data.last7_done,
        "best_weekday": best,
        "best_weekday_name": WEEKDAY_NAMES[best],
        "best_weekday_closed": best_closed,
        "best_weekday_done": best_done,
        "added_weekday": new_day,
        "added_weekday_name": WEEKDAY_NAMES[new_day],
    }
    text = (
        f"You completed {data.last21_done} of {data.last21_closed} occurrences "
        f"({pct(data.last21_done, data.last21_closed)}%) over the last 21 days and "
        f"{data.last7_done} in the last 7 days. {WEEKDAY_NAMES[best]} is your strongest day "
        f"({best_done} of {best_closed}); add {WEEKDAY_NAMES[new_day]}"
        f"{' to make the habit daily' if daily else ''}."
    )
    return Candidate(
        "R3", TYPES["R3"], proposed, evidence, text, delta, _confidence(data.closed, delta)
    )


def evaluate(
    data: RuleInput, habit_id: str
) -> tuple[Eligibility, list[Candidate], Candidate | None]:
    """(eligibility, every qualifying candidate, the single selected one)."""
    gate = eligibility(data)
    if not gate.eligible:
        return gate, [], None
    found = [c for c in (rule_r1(data), rule_r2(data), rule_r3(data)) if c is not None]
    stamped = [
        Candidate(
            c.rule,
            c.type,
            c.proposed,
            c.evidence,
            c.explanation,
            c.delta_pp,
            c.confidence,
            fingerprint(habit_id, data.schedule.version_number, c.rule, c.proposed),
        )
        for c in found
    ]
    stamped.sort(key=Candidate.priority_key)
    return gate, stamped, (stamped[0] if stamped else None)
