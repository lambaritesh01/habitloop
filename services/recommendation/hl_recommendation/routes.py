"""Recommendation Service HTTP API (``/api/recommendation/v1``). Every endpoint needs a verified Bearer token.

Recommendations are private to their owner (tenant AND user): other users and tenant administrators receive 404.
Generation and acceptance call Activity and Analytics with the caller's own token; nothing else does.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from habitloop_common.auth import Principal, get_principal
from habitloop_common.errors import ProblemError

from .schemas import (
    AcceptResult,
    DismissRequest,
    GenerateRequest,
    GenerateResult,
    RecommendationDetail,
    RecommendationOut,
)
from .service import RecommendationService

router = APIRouter(prefix="/api/recommendation/v1")

_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant/user override attempt"},
    404: {**_PROBLEM, "description": "Not found (also for another user's recommendation)"},
}
_UPSTREAM: dict[int | str, dict[str, Any]] = {
    503: {
        **_PROBLEM,
        "description": "UPSTREAM_UNAVAILABLE / NOT_CONFIGURED: retry the same request",
    },
}


def _service(request: Request) -> RecommendationService:
    service: RecommendationService | None = getattr(
        request.app.state, "recommendation_service", None
    )
    if service is None:  # database not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


def _token(request: Request) -> str:
    """The caller's already-verified bearer token, forwarded only to Activity/Analytics on the caller's behalf."""
    header = request.headers.get("authorization", "")
    return header[7:] if header[:7].lower() == "bearer " else ""


Svc = Annotated[RecommendationService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]
Token = Annotated[str, Depends(_token)]


@router.post(
    "/recommendations/generate",
    response_model=GenerateResult,
    tags=["recommendations"],
    summary="Evaluate the approved rules for one habit (idempotent; creates at most one active proposal)",
    description=(
        "Always 200 with an `outcome`: RECOMMENDED (new), EXISTING (the identical proposal is already active), "
        "INSUFFICIENT_HISTORY (needs 14 closed and 8 completed occurrences under the current schedule), "
        "NO_QUALIFYING_RECOMMENDATION, or BLOCKED (reason: PENDING_SCHEDULE_CHANGE, HABIT_ARCHIVED, "
        "ANALYTICS_BEHIND, DATA_INCOMPLETE, DISMISSED_COOLDOWN). Failures are problem+json, never an outcome."
    ),
    responses={**_AUTH, **_UPSTREAM, 409: {**_PROBLEM, "description": "ACCEPTANCE_IN_PROGRESS"}},
)
def generate(body: GenerateRequest, who: Caller, token: Token, svc: Svc) -> GenerateResult:
    return svc.generate(who, token, body.habit_id)


@router.get(
    "/recommendations",
    response_model=list[RecommendationOut],
    tags=["recommendations"],
    summary="Your recommendations, newest first (all statuses: this is also the history)",
    responses=_AUTH,
)
def list_recommendations(
    who: Caller,
    svc: Svc,
    status: Annotated[
        Literal["ACTIVE", "ACCEPTING", "ACCEPTED", "DISMISSED", "STALE", "EXPIRED"] | None, Query()
    ] = None,
    habit_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[RecommendationOut]:
    return svc.list_recommendations(who, status=status, habit_id=habit_id, limit=limit)


@router.get(
    "/recommendations/{recommendation_id}",
    response_model=RecommendationDetail,
    tags=["recommendations"],
    summary="One recommendation with its status history",
    responses=_AUTH,
)
def get_recommendation(recommendation_id: uuid.UUID, who: Caller, svc: Svc) -> RecommendationDetail:
    return svc.get(who, recommendation_id)


@router.post(
    "/recommendations/{recommendation_id}/accept",
    response_model=AcceptResult,
    tags=["recommendations"],
    summary="Apply the proposal as a new schedule version through Activity (idempotent; safe to retry)",
    description=(
        "Creates exactly one immutable schedule version effective at the next local midnight. A repeat returns the "
        "same version. If a previous attempt ended ambiguously (status ACCEPTING) this call completes it. 409 "
        "STALE_RECOMMENDATION when the schedule changed, the proposal expired or was replaced."
    ),
    responses={
        **_AUTH,
        **_UPSTREAM,
        409: {**_PROBLEM, "description": "STALE_RECOMMENDATION or RECOMMENDATION_DISMISSED"},
    },
)
def accept(recommendation_id: uuid.UUID, who: Caller, token: Token, svc: Svc) -> AcceptResult:
    return svc.accept(who, token, recommendation_id)


@router.post(
    "/recommendations/{recommendation_id}/dismiss",
    response_model=RecommendationOut,
    tags=["recommendations"],
    summary="Dismiss an active recommendation (the identical proposal is not re-offered for 14 days)",
    responses={
        **_AUTH,
        409: {
            **_PROBLEM,
            "description": "ACCEPTANCE_IN_PROGRESS, ALREADY_ACCEPTED or STALE_RECOMMENDATION",
        },
    },
)
def dismiss(
    recommendation_id: uuid.UUID, body: DismissRequest, who: Caller, svc: Svc
) -> RecommendationOut:
    return svc.dismiss(who, recommendation_id, body.reason)
