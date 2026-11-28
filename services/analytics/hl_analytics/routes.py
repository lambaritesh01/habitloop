"""Analytics Service HTTP API (``/api/analytics/v1``). Read-only; every endpoint needs a verified Bearer token.

There is NO endpoint that accepts events, projection updates, rebuilds or refreshes: events arrive only through the trusted internal
queue consumer and rebuilds are an operator CLI. Tenant and user keys come from the token; identifiers in the URL are looked up under the
caller's own keys only, so anything that is not the caller's is 404.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from habitloop_common.auth import Principal, get_principal
from habitloop_common.errors import ProblemError

from .schemas import (
    ChallengeProgress,
    Cohort,
    Dashboard,
    HabitSummary,
    RecommendationInput,
    TimingProfile,
)
from .service import AnalyticsService

router = APIRouter(prefix="/api/analytics/v1")
_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant/user override attempt"},
    404: {**_PROBLEM, "description": "Not found (also for another user's or tenant's data)"},
}


def _service(request: Request) -> AnalyticsService:
    service: AnalyticsService | None = getattr(request.app.state, "analytics_service", None)
    if service is None:  # DynamoDB not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


Svc = Annotated[AnalyticsService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]


@router.get("/dashboard", response_model=Dashboard, tags=["dashboard"],
            summary="Your habits (streaks, rates, today's closed state), challenges and a freshness token", responses=_AUTH)  # fmt: skip
def dashboard(who: Caller, svc: Svc) -> Dashboard:
    return svc.dashboard(who)


@router.get("/habits/{habit_id}/summary", response_model=HabitSummary, tags=["habits"],
            summary="Completion rate, 28-day weighted consistency, streaks and the 8-week trend", responses=_AUTH)  # fmt: skip
def habit_summary(habit_id: uuid.UUID, who: Caller, svc: Svc) -> HabitSummary:
    return svc.habit_summary(who, habit_id)


@router.get("/habits/{habit_id}/timing-profile", response_model=TimingProfile, tags=["habits"],
            summary="Completion timing by local two-hour bucket plus weekday performance (window today-28..today-1)", responses=_AUTH)  # fmt: skip
def timing_profile(habit_id: uuid.UUID, who: Caller, svc: Svc) -> TimingProfile:
    return svc.timing_profile(who, habit_id)


@router.get("/habits/{habit_id}/recommendation-input", response_model=RecommendationInput, tags=["recommendation-contract"],
            summary="The data contract the Recommendation Service reads (no recommendation is computed here)", responses=_AUTH)  # fmt: skip
def recommendation_input(habit_id: uuid.UUID, who: Caller, svc: Svc) -> RecommendationInput:
    return svc.recommendation_input(who, habit_id)


@router.get("/cohort", response_model=Cohort, tags=["cohort"],
            summary="Tenant cohort aggregates (withheld below the minimum cohort size)", responses=_AUTH)  # fmt: skip
def cohort(who: Caller, svc: Svc) -> Cohort:
    return svc.cohort(who)


@router.get("/challenges/{challenge_id}/progress", response_model=ChallengeProgress, tags=["challenges"],
            summary="Participant progress and rank/progress leaderboard (public, or private for participants)", responses=_AUTH)  # fmt: skip
def challenge_progress(challenge_id: uuid.UUID, who: Caller, svc: Svc) -> ChallengeProgress:
    return svc.challenge_progress(who, challenge_id)
