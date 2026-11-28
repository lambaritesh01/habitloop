"""Pure analytics calculations (ADR-016 definitions). No I/O, no clock: functions take ``today``.

Conventions
* A *fact* is one CLOSED occurrence (DONE or MISSED) stored with the schedule version it was
  generated under. OPEN and
  future occurrences are never facts, so they cannot affect any rate; days without a scheduled
  occurrence have no fact at all, so they can neither break a streak nor count as missed.
* ``completion_rate`` is a FRACTION in [0, 1] rounded to 4 decimals (DONE / (DONE + MISSED));
  ``consistency_score`` is a PERCENTAGE
  in [0, 100] rounded to 2 decimals, as the approved formula multiplies by 100. Both are ``None``
  when the denominator is zero.
* ``today`` is the habit's LOCAL calendar date; every window below is expressed in local occurrence
  dates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

DONE = "DONE"
MISSED = "MISSED"
RECENT_DAYS = 14
OLDER_WEIGHT = 0.5


@dataclass(frozen=True)
class Fact:
    local_date: date
    status: str  # DONE | MISSED
    completed_at: datetime | None = None
    timezone: str | None = None
    schedule_version_id: str | None = None
    late: bool = False


def _rate(done: int, closed: int) -> float | None:
    return round(done / closed, 4) if closed else None


def counts(facts: list[Fact]) -> dict[str, Any]:
    done = sum(1 for f in facts if f.status == DONE)
    missed = sum(1 for f in facts if f.status == MISSED)
    return {
        "closed": done + missed,
        "done": done,
        "missed": missed,
        "rate": _rate(done, done + missed),
    }


def between(facts: list[Fact], first: date, last: date) -> list[Fact]:
    return [f for f in facts if first <= f.local_date <= last]


def completion_rate(facts: list[Fact]) -> float | None:
    rate: float | None = counts(facts)["rate"]
    return rate


def consistency_score(facts: list[Fact], today: date) -> float | None:
    """100 x (recent14 DONE + 0.5 x older14 DONE) / (recent14 closed + 0.5 x older14 closed).

    recent14 = [today-13, today]; older14 = [today-27, today-14]. None when the denominator is 0.
    """
    recent = counts(between(facts, today - timedelta(days=RECENT_DAYS - 1), today))
    older = counts(
        between(
            facts, today - timedelta(days=2 * RECENT_DAYS - 1), today - timedelta(days=RECENT_DAYS)
        )
    )
    denominator = recent["closed"] + OLDER_WEIGHT * older["closed"]
    if denominator == 0:
        return None
    score: float = round(100 * (recent["done"] + OLDER_WEIGHT * older["done"]) / denominator, 2)
    return score


def streaks(facts: list[Fact]) -> dict[str, Any]:
    """Consecutive scheduled DONE occurrences; MISSED breaks the run (OPEN/unscheduled absent)."""
    ordered = sorted(facts, key=lambda f: f.local_date)
    longest = run = 0
    for fact in ordered:
        run = run + 1 if fact.status == DONE else 0
        longest = max(longest, run)
    current = 0
    for fact in reversed(ordered):
        if fact.status != DONE:
            break
        current += 1
    last_done = max((f.local_date for f in ordered if f.status == DONE), default=None)
    return {"current": current, "longest": longest, "last_done_date": last_done}


def iso_week_label(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def week_start(day: date) -> date:
    return day - timedelta(days=day.isoweekday() - 1)


def trend(facts: list[Fact], today: date, weeks: int = 8) -> list[dict[str, Any]]:
    """The ``weeks`` ISO weeks up to the one containing ``today``, oldest first; empty weeks keep
    ``rate = None`` (a gap, never zero)."""
    first = week_start(today) - timedelta(weeks=weeks - 1)
    out: list[dict[str, Any]] = []
    for i in range(weeks):
        start = first + timedelta(weeks=i)
        c = counts(between(facts, start, start + timedelta(days=6)))
        out.append({"iso_week": iso_week_label(start), "week_start": start, **c})
    return out


def local_minute(fact: Fact) -> int | None:
    """Local minute of day of the actual completion (DONE facts), in the occurrence's own zone."""
    if fact.status != DONE or fact.completed_at is None or fact.timezone is None:
        return None
    local = fact.completed_at.astimezone(ZoneInfo(fact.timezone))
    return local.hour * 60 + local.minute


def timing(facts: list[Fact], first: date, last: date) -> dict[str, Any]:
    """Completion timing in [first, last]: counts per local two-hour bucket plus exact completions.

    The exact list is part of the contract because the approved R1 rule needs the share of
    completions within +-60 minutes of the
    current target time, which two-hour buckets alone cannot answer."""
    completions = []
    buckets = [0] * 12
    for f in sorted(between(facts, first, last), key=lambda x: x.local_date):
        minute = local_minute(f)
        if minute is None:
            continue
        buckets[minute // 120] += 1
        completions.append(
            {
                "local_date": f.local_date,
                "iso_weekday": f.local_date.isoweekday(),
                "local_minute": minute,
                "bucket": minute // 120,
                "schedule_version_id": f.schedule_version_id,
                "late": f.late,
            }
        )
    return {
        "bucket_counts": [
            {"bucket": i, "start_hour": 2 * i, "done": n} for i, n in enumerate(buckets)
        ],
        "sample_size": len(completions),
        "completions": completions,
    }


def weekday_stats(facts: list[Fact], first: date, last: date) -> list[dict[str, Any]]:
    window = between(facts, first, last)
    out = []
    for iso in range(1, 8):
        c = counts([f for f in window if f.local_date.isoweekday() == iso])
        out.append({"iso_weekday": iso, **c})
    return out


def summary(facts: list[Fact], today: date) -> dict[str, Any]:
    """Everything the habit endpoints serve, derived deterministically from facts and ``today``."""
    return {
        "as_of_date": today,
        "totals": counts(facts),
        "completion_rate": completion_rate(facts),
        "consistency_score": consistency_score(facts, today),
        "streak": streaks(facts),
        "trend": trend(facts, today),
    }


def recommendation_window(today: date) -> tuple[date, date]:
    """The approved observation window [today-28, today-1]."""
    return today - timedelta(days=28), today - timedelta(days=1)
