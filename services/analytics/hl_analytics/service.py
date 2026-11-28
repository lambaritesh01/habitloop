"""Analytics read side: key-based queries with explicit application authorisation (DynamoDB has no row-level security).

Authorisation boundary
* The partition key of every private read is built from the VERIFIED token
  (``T#<tenant>#U#<user>``); a client can never supply a
  tenant or user id, so another user's habit, even inside the same tenant, simply does not exist
  under the caller's partition (404).
* Tenant cohorts read only ``T#<tenant>#COHORT`` for the token's tenant and expose aggregates (and
  anonymous ranks), never identities.
* Challenge analytics: public challenges are visible to any authenticated user (rank and progress
  only); private ones to participants
  and to administrators of the owning tenant; everyone else gets 404.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from habitloop_common.auth import Principal
from habitloop_common.clock import Clock
from habitloop_common.errors import ProblemError
from habitloop_common.logging import audit
from habitloop_common.metrics import Metrics

from . import domain
from .projector import Projector, current_version
from .schemas import (
    ChallengeInfo,
    ChallengeProgress,
    Cohort,
    Dashboard,
    DashboardChallenge,
    DashboardHabit,
    Freshness,
    HabitSummary,
    LeaderboardRow,
    MyChallenge,
    MyWeek,
    RecommendationInput,
    ScheduleVersionView,
    TimingProfile,
    TopStreak,
    Totals,
    VersionScope,
    WeekCohort,
    WeekdayStat,
    WindowStats,
)
from .store import Store, challenge_pk, cohort_pk, user_pk

LEADERBOARD_LIMIT = 25


def _not_found(detail: str = "Not found") -> ProblemError:
    return ProblemError(404, "Not Found", detail, code="NOT_FOUND")


class AnalyticsService:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        metrics: Metrics,
        projector: Projector,
        min_cohort_size: int = 3,
    ) -> None:
        self._store = store
        self._clock = clock
        self._metrics = metrics
        self._projector = projector
        self._min_cohort = min_cohort_size

    # ---- helpers ---------------------------------------------------------------------------------------------------------------
    def _deny(self, what: str) -> ProblemError:
        self._metrics.emit("AuthorizationDenied", Resource=what)
        audit("analytics.access.denied", resource=what)
        return _not_found()

    def _freshness(self, who: Principal, summary: dict[str, Any] | None, today: date) -> Freshness:
        dash = self._store.get(user_pk(str(who.tenant_id), str(who.user_id)), "DASH") or {}
        return Freshness(
            summary_updated_at=(summary or {}).get("updated_at"),
            summary_revision=(summary or {}).get("rev"),
            as_of_date=today,
            dashboard_version=int(dash.get("version", 0)),
        )

    def _known_habit(self, who: Principal, habit: uuid.UUID) -> dict[str, Any]:
        pk = user_pk(str(who.tenant_id), str(who.user_id))
        meta = self._store.get(pk, f"HM#{habit}")
        if meta is None and self._store.get(pk, f"HS#{habit}") is None:
            raise self._deny("habit")
        return meta or {}

    # ---- habit endpoints -------------------------------------------------------------------------------------------------------------
    def habit_summary(self, who: Principal, habit: uuid.UUID) -> HabitSummary:
        meta = self._known_habit(who, habit)
        t, u = str(who.tenant_id), str(who.user_id)
        self._projector.refresh_habit(
            t, u, str(habit)
        )  # rolling windows are never served for yesterday's date
        s = self._store.get(user_pk(t, u), f"HS#{habit}") or {}
        today = date.fromisoformat(s["as_of_date"])
        return HabitSummary(
            habit_id=habit,
            status=meta.get("status", "UNKNOWN"),
            timezone=s["timezone"],
            current_schedule_version_id=s.get("current_schedule_version_id"),
            completion_rate=s.get("completion_rate"),
            consistency_score=s.get("consistency_score"),
            totals=s["totals"],
            streak=s["streak"],
            trend=s["trend"],
            freshness=self._freshness(who, s, today),
        )

    def _timing(
        self, who: Principal, habit: uuid.UUID
    ) -> tuple[TimingProfile, dict[str, Any], Any]:
        t, u = str(who.tenant_id), str(who.user_id)
        self._projector.refresh_habit(t, u, str(habit))
        st = self._projector.habit_state(t, u, str(habit), self._clock.now())
        first, last = domain.recommendation_window(st["today"])
        prof = domain.timing(st["facts"], first, last)
        s = self._store.get(user_pk(t, u), f"HS#{habit}") or {}
        profile = TimingProfile(
            habit_id=habit,
            timezone=st["timezone"],
            window_from=first,
            window_to=last,
            sample_size=prof["sample_size"],
            bucket_counts=prof["bucket_counts"],
            completions=prof["completions"],
            weekdays=[
                WeekdayStat.model_validate(w)
                for w in domain.weekday_stats(st["facts"], first, last)
            ],
            freshness=self._freshness(who, s, st["today"]),
        )
        return profile, s, st

    def timing_profile(self, who: Principal, habit: uuid.UUID) -> TimingProfile:
        self._known_habit(who, habit)
        return self._timing(who, habit)[0]

    def recommendation_input(self, who: Principal, habit: uuid.UUID) -> RecommendationInput:
        meta = self._known_habit(who, habit)
        profile, _, st = self._timing(who, habit)
        today: date = st["today"]
        window = domain.recommendation_window(today)

        def stats(first: date, last: date) -> WindowStats:
            return WindowStats(
                window_from=first,
                window_to=last,
                totals=Totals.model_validate(
                    domain.counts(domain.between(st["facts"], first, last))
                ),
            )

        version = st["version"]
        superseded = set(st["meta"].get("superseded_ids") or [])
        current = current_version(st["versions"], superseded, self._clock.now()) or version
        view = (
            ScheduleVersionView(
                **{k: current[k] for k in ScheduleVersionView.model_fields if k in current}
            )
            if current
            else None
        )
        scope_id = str(view.schedule_version_id) if view else None
        scoped = [f for f in st["facts"] if scope_id and f.schedule_version_id == scope_id]

        def scoped_stats(first: date, last: date) -> WindowStats:
            return WindowStats(
                window_from=first,
                window_to=last,
                totals=Totals.model_validate(domain.counts(domain.between(scoped, first, last))),
            )

        sprof = domain.timing(scoped, *window)
        version_scoped = VersionScope(
            schedule_version_id=view.schedule_version_id if view else None,
            observation_window=scoped_stats(*window),
            last_21_days=scoped_stats(today - timedelta(days=21), today - timedelta(days=1)),
            last_7_days=scoped_stats(today - timedelta(days=7), today - timedelta(days=1)),
            weekdays=[WeekdayStat.model_validate(w) for w in domain.weekday_stats(scoped, *window)],
            sample_size=sprof["sample_size"],
            bucket_counts=sprof["bucket_counts"],
            completions=sprof["completions"],
        )
        return RecommendationInput(
            habit_id=habit,
            habit_status=meta.get("status", "UNKNOWN"),
            unit=meta.get("unit"),
            target_value=meta.get("target_value"),
            current_schedule=view,
            observation_window=stats(*window),
            last_21_days=stats(today - timedelta(days=21), today - timedelta(days=1)),
            last_7_days=stats(today - timedelta(days=7), today - timedelta(days=1)),
            timing=profile,
            version_scoped=version_scoped,
            data_gaps={
                "done_without_zone": sum(
                    1 for f in st["facts"] if f.status == "DONE" and f.timezone is None
                ),
                "facts_without_version": sum(
                    1 for f in st["facts"] if f.schedule_version_id is None
                ),
            },
            freshness=profile.freshness,
        )

    # ---- dashboard ----------------------------------------------------------------------------------------------------------------------
    def dashboard(self, who: Principal) -> Dashboard:
        t, u = str(who.tenant_id), str(who.user_id)
        pk = user_pk(t, u)
        habits: list[DashboardHabit] = []
        today_utc = self._clock.now().date()
        for hm in self._store.query(pk, prefix="HS#"):
            habit = str(hm["habit_id"])
            self._projector.refresh_habit(t, u, habit)
            s = self._store.get(pk, f"HS#{habit}") or {}
            meta = self._store.get(pk, f"HM#{habit}") or {}
            today = s.get("as_of_date", today_utc.isoformat())
            fact = self._store.get(pk, f"H#{habit}#D#{today}")
            habits.append(
                DashboardHabit(
                    habit_id=uuid.UUID(habit),
                    status=meta.get("status", "UNKNOWN"),
                    completion_rate=s.get("completion_rate"),
                    consistency_score=s.get("consistency_score"),
                    current_streak=s["streak"]["current"],
                    longest_streak=s["streak"]["longest"],
                    closed_today=fact["status"] if fact else None,
                )
            )
        challenges = [
            DashboardChallenge(
                challenge_id=m["challenge_id"],
                status=m["status"],
                progress=m["progress"],
                target_value=m["target_value"],
                finalized=m.get("finalized", False),
            )
            for m in self._store.query(pk, prefix="CHP#")
        ]
        return Dashboard(
            habits=habits, challenges=challenges, freshness=self._freshness(who, None, today_utc)
        )

    # ---- cohort -------------------------------------------------------------------------------------------------------------------------
    def cohort(self, who: Principal) -> Cohort:
        t, u = str(who.tenant_id), str(who.user_id)
        today = self._clock.now().date()  # cohort weeks are ISO weeks of the UTC date
        this_label = domain.iso_week_label(today)
        prev_label = domain.iso_week_label(today - timedelta(days=7))
        pk = cohort_pk(t)

        def week(label: str) -> list[dict[str, Any]]:
            return [
                i for i in self._store.query(pk, prefix=f"W#{label}#") if i.get("closed", 0) > 0
            ]

        def agg(label: str, rows: list[dict[str, Any]], hide: bool) -> WeekCohort:
            rates = [r["rate"] for r in rows if r.get("rate") is not None]
            avg = round(sum(rates) / len(rates), 4) if rates and not hide else None
            return WeekCohort(
                iso_week=label, active_members=0 if hide else len(rows), average_completion_rate=avg
            )

        this_rows, prev_rows = week(this_label), week(prev_label)
        hide = len(this_rows) < self._min_cohort
        members = self._store.query(pk, prefix="M#")
        streaks = sorted(
            (m for m in members if m.get("best_current_streak", 0) > 0),
            key=lambda m: -m["best_current_streak"],
        )
        top = (
            []
            if hide
            else [
                TopStreak(
                    rank=i + 1,
                    current_streak=int(m["best_current_streak"]),
                    is_me=m["user_id"] == u,
                )
                for i, m in enumerate(streaks[:5])
            ]
        )
        mine = next((r for r in this_rows if r["user_id"] == u), None)
        self._metrics.emit("CohortRead", Insufficient=str(hide).lower())
        return Cohort(
            min_cohort_size=self._min_cohort,
            insufficient_cohort=hide,
            this_week=agg(this_label, this_rows, hide),
            previous_week=agg(prev_label, prev_rows, hide or len(prev_rows) < self._min_cohort),
            participation_count=None
            if hide
            else sum(1 for m in members if m.get("active_challenges", 0) > 0),
            top_streaks=top,
            me=MyWeek(
                iso_week=this_label,
                closed=int(mine["closed"]) if mine else 0,
                rate=mine.get("rate") if mine else None,
            ),
        )

    # ---- challenges ---------------------------------------------------------------------------------------------------------------------
    def challenge_progress(self, who: Principal, challenge: uuid.UUID) -> ChallengeProgress:
        t, u = str(who.tenant_id), str(who.user_id)
        pk = challenge_pk(str(challenge))
        meta = self._store.get(pk, "META")
        mine = self._store.get(pk, f"P#{u}")
        ranked = self._store.query(pk, index="GSI1", limit=LEADERBOARD_LIMIT)
        first = mine or meta or (ranked[0] if ranked else None)
        if first is None:
            raise self._deny("challenge")
        visibility = (meta or {}).get("visibility") or first["visibility"]
        owner = (meta or {}).get("owner_tenant_id") or first["owner_tenant_id"]
        participating = mine is not None and mine.get("status") in ("ACTIVE", "COMPLETED")
        if visibility == "PRIVATE" and not (participating or (who.is_admin and owner == t)):
            raise self._deny("challenge")
        rows: list[LeaderboardRow] = []
        rank = 0
        for i, item in enumerate(ranked):
            if i == 0 or item["progress"] != ranked[i - 1]["progress"]:
                rank = i + 1
            rows.append(
                LeaderboardRow(rank=rank, progress=item["progress"], is_me=item["user_id"] == u)
            )
        my: MyChallenge | None = None
        if mine is not None:
            my_rank = None
            if mine["status"] != "LEFT":
                my_rank = 1 + self._store.count(
                    pk, index="GSI1", lt=f"S#{999999 - mine['progress']:06d}#"
                )
            my = MyChallenge(
                status=mine["status"],
                progress=mine["progress"],
                target_value=mine["target_value"],
                rank=my_rank,
                finalized=mine.get("finalized", False),
                reconciled=mine.get("reconciled", False),
            )
        count = self._store.count(pk, index="GSI1")
        info = ChallengeInfo(
            challenge_id=challenge,
            visibility=visibility,
            status=(meta or {}).get("status", "UNKNOWN"),
            target_value=(meta or {}).get("target_value", first.get("target_value")),
            starts_on=(meta or {}).get("starts_on"),
            ends_on=(meta or {}).get("ends_on"),
        )
        return ChallengeProgress(
            challenge=info,
            participant_count=count,
            me=my,
            leaderboard=rows,
            projection_version=(meta or {}).get("entity_version"),
        )
