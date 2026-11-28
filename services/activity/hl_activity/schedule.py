"""Schedule mathematics: time zones, DST, effective boundaries and occurrence generation.

Rules (approved ADR-016 section 3.6):
* a DST gap moves a local time FORWARD to the first valid instant (zoneinfo ``fold=0`` resolves a
  non-existent local time with the offset in force before the transition);
* an ambiguous local time uses the FIRST occurrence (``fold=0``);
* a local day is ``[day_start, closes_at)`` where ``closes_at`` is the start of the next local day;
* a schedule edit becomes effective at the next local midnight of the zone currently in force.

All results are timezone-aware UTC datetimes. Pure functions: no I/O, no clock access.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

HORIZON_DAYS = 14  # occurrences are materialised for today .. today + 13 local days
LATE_WINDOW = timedelta(hours=24)  # elapsed hours after closes_at (not "one calendar day")
MIDNIGHT = time(0, 0)


@dataclass(frozen=True)
class Schedule:
    frequency: str  # DAILY | WEEKLY_DAYS
    weekdays: tuple[int, ...]  # ISO weekdays 1 (Mon) .. 7 (Sun), sorted, distinct
    window_start: time
    window_end: time
    timezone: str


def local_to_utc(day: date, at: time, tz: ZoneInfo) -> datetime:
    """UTC instant for a local wall-clock time (gap -> forward, ambiguous -> first occurrence)."""
    return datetime.combine(day, at.replace(fold=0), tzinfo=tz).astimezone(UTC)


def day_start(day: date, tz: ZoneInfo) -> datetime:
    """First valid instant of a local date."""
    return local_to_utc(day, MIDNIGHT, tz)


def day_bounds(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """(day_start, closes_at): half-open local day; ``closes_at`` starts the next local day."""
    return day_start(day, tz), day_start(day + timedelta(days=1), tz)


def local_today(now: datetime, tz: ZoneInfo) -> date:
    return now.astimezone(tz).date()


def next_local_midnight(now: datetime, tz: ZoneInfo) -> datetime:
    """The effective boundary of a schedule edit: start of the next local day in ``tz``."""
    return day_start(local_today(now, tz) + timedelta(days=1), tz)


def first_date_at_or_after(instant: datetime, tz: ZoneInfo) -> date:
    """First local date in ``tz`` whose first valid instant is at or after ``instant``."""
    candidate = instant.astimezone(tz).date()
    return candidate if day_start(candidate, tz) >= instant else candidate + timedelta(days=1)


def first_version_effective(now: datetime, tz: ZoneInfo) -> tuple[date, datetime]:
    """A new habit's first version starts with today's local date, so today's occurrence exists."""
    today = local_today(now, tz)
    return today, day_start(today, tz)


def edit_version_effective(
    now: datetime, current_tz: ZoneInfo, new_tz: ZoneInfo
) -> tuple[date, datetime]:
    """Effective point of an edit.

    The boundary is the next local midnight of the zone CURRENTLY in force, so today's occurrence
    always completes under the schedule it was generated for. The new version then starts on the
    first local date of ITS zone that begins at or after that boundary: occurrences of consecutive
    versions never overlap (a zone change may leave a gap of under a day, never an overlap).
    """
    boundary = next_local_midnight(now, current_tz)
    effective_date = first_date_at_or_after(boundary, new_tz)
    return effective_date, day_start(effective_date, new_tz)


def occurrence_rows(
    schedule: Schedule,
    *,
    effective_from: date,
    next_effective_utc: datetime | None,
    from_date: date,
    to_date: date,
) -> list[dict[str, Any]]:
    """Deterministic occurrence rows for ``schedule`` between two local dates (inclusive).

    Only dates on or after ``effective_from`` whose weekday is scheduled and that start before the
    next version takes over are returned, so repeated calls produce identical rows (idempotent).
    """
    tz = ZoneInfo(schedule.timezone)
    rows: list[dict[str, Any]] = []
    day = max(from_date, effective_from)
    while day <= to_date:
        if day.isoweekday() in schedule.weekdays:
            start, closes = day_bounds(day, tz)
            if next_effective_utc is None or start < next_effective_utc:
                rows.append(
                    {
                        "local_date": day.isoformat(),
                        "day_start_utc": start.isoformat(),
                        "window_start_utc": local_to_utc(
                            day, schedule.window_start, tz
                        ).isoformat(),
                        "window_end_utc": local_to_utc(day, schedule.window_end, tz).isoformat(),
                        "closes_at": closes.isoformat(),
                    }
                )
        day += timedelta(days=1)
    return rows
