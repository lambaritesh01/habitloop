"""Analytics API response models.

``completion_rate`` is a FRACTION (0..1); ``consistency_score`` is a PERCENTAGE (0..100).

Nothing here carries a tenant id, e-mail address, alias or another user's identifier.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class Totals(BaseModel):
    closed: int
    done: int
    missed: int
    rate: float | None = Field(
        default=None,
        description="DONE / (DONE + MISSED) as a fraction; null without closed occurrences",
    )


class Streak(BaseModel):
    current: int
    longest: int
    last_done_date: date | None = None


class WeekPoint(Totals):
    iso_week: str = Field(examples=["2026-W49"])
    week_start: date


class Freshness(BaseModel):
    summary_updated_at: datetime | None = None
    summary_revision: int | None = None
    as_of_date: date = Field(description="Local date the rolling windows were computed for")
    dashboard_version: int = Field(
        description="ETag-style token that changes whenever the projection of this user changes"
    )


class HabitSummary(BaseModel):
    habit_id: uuid.UUID
    status: Literal["ACTIVE", "ARCHIVED", "UNKNOWN"]
    timezone: str
    current_schedule_version_id: uuid.UUID | None = None
    completion_rate: float | None = None
    consistency_score: float | None = Field(
        default=None, description="28-day weighted percentage; null without closed occurrences"
    )
    totals: Totals
    streak: Streak
    trend: list[WeekPoint] = Field(
        description="Eight ISO weeks, oldest first; weeks without closed occurrences have rate null"
    )
    freshness: Freshness


class BucketCount(BaseModel):
    bucket: int
    start_hour: int
    done: int


class Completion(BaseModel):
    local_date: date
    iso_weekday: int
    local_minute: int
    bucket: int
    schedule_version_id: uuid.UUID | None = None
    late: bool


class WeekdayStat(Totals):
    iso_weekday: int


class TimingProfile(BaseModel):
    habit_id: uuid.UUID
    timezone: str
    window_from: date
    window_to: date
    sample_size: int
    bucket_counts: list[BucketCount]
    completions: list[Completion]
    weekdays: list[WeekdayStat]
    freshness: Freshness


class ScheduleVersionView(BaseModel):
    schedule_version_id: uuid.UUID
    version_number: int
    frequency: Literal["DAILY", "WEEKLY_DAYS"]
    weekdays: list[int]
    window_start: str
    window_end: str
    timezone: str
    effective_from: date


class WindowStats(BaseModel):
    window_from: date
    window_to: date
    totals: Totals


class VersionScope(BaseModel):
    """The same statistics restricted to occurrences generated under ONE schedule version.

    The approved recommendation rules evaluate only the habit's current schedule version (a schedule
    change resets the evidence). Occurrences without a recorded version (events older than the
    Phase 3E contract) are excluded and counted in ``data_gaps.facts_without_version``."""

    schedule_version_id: uuid.UUID | None
    observation_window: WindowStats
    last_21_days: WindowStats
    last_7_days: WindowStats
    weekdays: list[WeekdayStat]
    sample_size: int
    bucket_counts: list[BucketCount]
    completions: list[Completion]


class RecommendationInput(BaseModel):
    """Everything the approved R1/R2/R3 rules read; no recommendation is computed here."""

    habit_id: uuid.UUID
    habit_status: Literal["ACTIVE", "ARCHIVED", "UNKNOWN"]
    unit: str | None = None
    target_value: float | None = None
    current_schedule: ScheduleVersionView | None
    observation_window: WindowStats = Field(description="[today-28, today-1]: closed/DONE counts")
    last_21_days: WindowStats = Field(description="[today-21, today-1]")
    last_7_days: WindowStats = Field(description="[today-7, today-1]")
    timing: TimingProfile
    version_scoped: VersionScope = Field(
        description="Phase 3F additive block: statistics of the current schedule version only"
    )
    data_gaps: dict[str, int] = Field(
        description="done_without_zone: DONE occurrences whose completion zone is unknown; "
        "facts_without_version: closed occurrences with no schedule version (rebuild needed)"
    )
    freshness: Freshness


class DashboardHabit(BaseModel):
    habit_id: uuid.UUID
    status: Literal["ACTIVE", "ARCHIVED", "UNKNOWN"]
    completion_rate: float | None = None
    consistency_score: float | None = None
    current_streak: int
    longest_streak: int
    closed_today: Literal["DONE", "MISSED"] | None = Field(
        default=None, description="Today's closed occurrence, if any (open ones are not projected)"
    )


class DashboardChallenge(BaseModel):
    challenge_id: uuid.UUID
    status: Literal["ACTIVE", "COMPLETED", "LEFT"]
    progress: int
    target_value: int
    finalized: bool


class Dashboard(BaseModel):
    habits: list[DashboardHabit]
    challenges: list[DashboardChallenge]
    freshness: Freshness


class TopStreak(BaseModel):
    rank: int
    current_streak: int
    is_me: bool


class WeekCohort(BaseModel):
    iso_week: str
    active_members: int
    average_completion_rate: float | None = None


class MyWeek(BaseModel):
    iso_week: str
    closed: int
    rate: float | None = None


class Cohort(BaseModel):
    """Tenant cohort aggregates.

    Eligible: tenant members with at least one closed occurrence in the ISO week. Aggregates are
    withheld (``insufficient_cohort``) below the minimum cohort size so one member's data cannot be
    inferred.
    """

    scope: Literal["TENANT"] = "TENANT"
    min_cohort_size: int
    insufficient_cohort: bool
    this_week: WeekCohort
    previous_week: WeekCohort
    participation_count: int | None = Field(
        default=None, description="Members currently in at least one challenge"
    )
    top_streaks: list[TopStreak]
    me: MyWeek


class LeaderboardRow(BaseModel):
    rank: int
    progress: int
    is_me: bool


class MyChallenge(BaseModel):
    status: Literal["ACTIVE", "COMPLETED", "LEFT"]
    progress: int
    target_value: int
    rank: int | None = None
    finalized: bool
    reconciled: bool


class ChallengeInfo(BaseModel):
    challenge_id: uuid.UUID
    visibility: Literal["PUBLIC", "PRIVATE"]
    status: Literal["ACTIVE", "CANCELLED", "UNKNOWN"]
    target_value: int | None = None
    starts_on: date | None = None
    ends_on: date | None = None


class ChallengeProgress(BaseModel):
    challenge: ChallengeInfo
    participant_count: int
    me: MyChallenge | None = None
    leaderboard: list[LeaderboardRow] = Field(
        description="Rank and progress only; aliases come from the Challenge Service"
    )
    projection_version: int | None = Field(
        default=None, description="Highest entity_version applied for this challenge's metadata"
    )
