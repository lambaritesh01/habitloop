"""Challenge Service HTTP API (``/api/challenge/v1``). Every endpoint needs a verified Bearer token.

Public challenges are discoverable and joinable from any tenant; private challenges are visible only to their
creator, the owning tenant's administrators, invitees and participants (everyone else gets 404). Other users
see participants only as alias, progress and rank.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from habitloop_common.auth import Principal, get_principal
from habitloop_common.errors import ProblemError

from .schemas import (
    ChallengeCreate,
    ChallengeOut,
    ChallengePatch,
    CommunityCreate,
    CommunityOut,
    InvitationCreate,
    InvitationCreated,
    InvitationDecision,
    InvitationOut,
    JoinRequest,
    LeaderboardEntry,
    MemberOut,
    ProgressOut,
)
from .service import ChallengeService

router = APIRouter(prefix="/api/challenge/v1")

_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant/user override attempt, or not permitted"},
    404: {**_PROBLEM, "description": "Not found (also for hidden private challenges)"},
}


def _service(request: Request) -> ChallengeService:
    service: ChallengeService | None = getattr(request.app.state, "challenge_service", None)
    if service is None:  # database not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


def _token(request: Request) -> str:
    """The caller's already-verified bearer token, forwarded only to Activity/User on the caller's behalf."""
    header = request.headers.get("authorization", "")
    return header[7:] if header[:7].lower() == "bearer " else ""


Svc = Annotated[ChallengeService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]
Token = Annotated[str, Depends(_token)]


# ---- communities ----------------------------------------------------------------------------------
@router.post("/communities", status_code=201, response_model=CommunityOut, tags=["communities"],
             summary="Create a community in your tenant (you become its owner)",
             responses={**_AUTH, 409: _PROBLEM, 422: _PROBLEM})  # fmt: skip
def create_community(body: CommunityCreate, who: Caller, svc: Svc) -> CommunityOut:
    return svc.create_community(who, body)


@router.get("/communities", response_model=list[CommunityOut], tags=["communities"],
            summary="Communities of your tenant", responses=_AUTH)  # fmt: skip
def list_communities(who: Caller, svc: Svc) -> list[CommunityOut]:
    return svc.list_communities(who)


@router.get("/communities/{community_id}", response_model=CommunityOut, tags=["communities"],
            summary="One community of your tenant", responses=_AUTH)  # fmt: skip
def get_community(community_id: uuid.UUID, who: Caller, svc: Svc) -> CommunityOut:
    return svc.get_community(who, community_id)


@router.get("/communities/{community_id}/members", response_model=list[MemberOut], tags=["communities"],
            summary="Members of a community of your tenant", responses=_AUTH)  # fmt: skip
def community_members(community_id: uuid.UUID, who: Caller, svc: Svc) -> list[MemberOut]:
    return svc.community_members(who, community_id)


@router.post("/communities/{community_id}/join", response_model=CommunityOut, tags=["communities"],
             summary="Join a community of your tenant", responses=_AUTH)  # fmt: skip
def join_community(community_id: uuid.UUID, who: Caller, svc: Svc) -> CommunityOut:
    return svc.join_community(who, community_id)


@router.post("/communities/{community_id}/leave", status_code=204, tags=["communities"],
             summary="Leave a community (the owner cannot)", responses={**_AUTH, 409: _PROBLEM})  # fmt: skip
def leave_community(community_id: uuid.UUID, who: Caller, svc: Svc) -> Response:
    svc.leave_community(who, community_id)
    return Response(status_code=204)


@router.delete("/communities/{community_id}/members/{user_id}", status_code=204, tags=["communities"],
               summary="Remove a member (community owner or tenant administrator)",
               responses={**_AUTH, 409: _PROBLEM})  # fmt: skip
def remove_member(community_id: uuid.UUID, user_id: uuid.UUID, who: Caller, svc: Svc) -> Response:
    svc.remove_member(who, community_id, user_id)
    return Response(status_code=204)


# ---- challenges -------------------------------------------------------------------------------------
@router.post("/challenges", status_code=201, response_model=ChallengeOut, tags=["challenges"],
             summary="Create a public or private challenge", responses={**_AUTH, 422: _PROBLEM})  # fmt: skip
def create_challenge(body: ChallengeCreate, who: Caller, svc: Svc) -> ChallengeOut:
    return svc.create_challenge(who, body)


@router.get(
    "/challenges",
    response_model=list[ChallengeOut],
    tags=["challenges"],
    summary="List challenges you may see",
    description=(
        "`scope=public`: every public challenge of any tenant. `scope=mine`: challenges you manage, "
        "participate in or are invited to. `scope=feed` (default): everything visible to you. Public "
        "challenges never expose the owning tenant or creator."
    ),
    responses=_AUTH,
)
def list_challenges(
    who: Caller,
    svc: Svc,
    scope: Literal["feed", "mine", "public"] = "feed",
    community_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ChallengeOut]:
    return svc.list_challenges(who, scope, community_id, limit)


@router.get("/challenges/{challenge_id}", response_model=ChallengeOut, tags=["challenges"],
            summary="One challenge you may see", responses=_AUTH)  # fmt: skip
def get_challenge(challenge_id: uuid.UUID, who: Caller, svc: Svc) -> ChallengeOut:
    return svc.get_challenge(who, challenge_id)


@router.patch(
    "/challenges/{challenge_id}",
    response_model=ChallengeOut,
    tags=["challenges"],
    summary="Update a challenge (creator or tenant administrator)",
    description=(
        "Name and description may always change. Target, dates, visibility and community may change only "
        "before anyone has joined (409 CHALLENGE_LOCKED afterwards) so history is never rewritten."
    ),
    responses={**_AUTH, 409: _PROBLEM, 422: _PROBLEM},
)
def update_challenge(
    challenge_id: uuid.UUID, body: ChallengePatch, who: Caller, svc: Svc
) -> ChallengeOut:
    return svc.update_challenge(who, challenge_id, body)


@router.post("/challenges/{challenge_id}/cancel", response_model=ChallengeOut, tags=["challenges"],
             summary="Cancel a challenge (idempotent; progress is preserved)", responses=_AUTH)  # fmt: skip
def cancel_challenge(challenge_id: uuid.UUID, who: Caller, svc: Svc) -> ChallengeOut:
    return svc.cancel_challenge(who, challenge_id)


@router.post("/challenges/{challenge_id}/join", status_code=201, response_model=ProgressOut,
             tags=["participation"],
             summary="Join with one of your habits (public challenges; the creator of a private one)",
             responses={**_AUTH, 409: _PROBLEM, 503: _PROBLEM})  # fmt: skip
def join(
    challenge_id: uuid.UUID, body: JoinRequest, who: Caller, svc: Svc, token: Token
) -> ProgressOut:
    return svc.join(who, token, challenge_id, body.habit_id)


@router.post("/challenges/{challenge_id}/leave", status_code=204, tags=["participation"],
             summary="Leave a challenge (you cannot rejoin; completed participations cannot be left)",
             responses={**_AUTH, 409: _PROBLEM})  # fmt: skip
def leave(challenge_id: uuid.UUID, who: Caller, svc: Svc) -> Response:
    svc.leave(who, challenge_id)
    return Response(status_code=204)


@router.get("/challenges/{challenge_id}/progress", response_model=ProgressOut, tags=["participation"],
            summary="Your own progress and ledger", responses=_AUTH)  # fmt: skip
def progress(challenge_id: uuid.UUID, who: Caller, svc: Svc) -> ProgressOut:
    return svc.progress(who, challenge_id)


@router.get("/challenges/{challenge_id}/leaderboard", response_model=list[LeaderboardEntry],
            tags=["participation"],
            summary="Leaderboard: alias, progress and rank only", responses=_AUTH)  # fmt: skip
def leaderboard(
    challenge_id: uuid.UUID, who: Caller, svc: Svc, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[LeaderboardEntry]:
    return svc.leaderboard(who, challenge_id, limit)


# ---- invitations ------------------------------------------------------------------------------------
@router.post("/challenges/{challenge_id}/invitations", status_code=201, response_model=InvitationCreated,
             tags=["invitations"],
             summary="Invite a user of your tenant to a private challenge (7 days, single use)",
             responses={**_AUTH, 409: _PROBLEM, 422: _PROBLEM})  # fmt: skip
def invite(
    challenge_id: uuid.UUID, body: InvitationCreate, who: Caller, svc: Svc
) -> InvitationCreated:
    return svc.invite(who, challenge_id, body.invitee_user_id)


@router.get("/invitations", response_model=list[InvitationOut], tags=["invitations"],
            summary="Your pending invitations", responses=_AUTH)  # fmt: skip
def my_invitations(who: Caller, svc: Svc) -> list[InvitationOut]:
    return svc.my_invitations(who)


@router.post("/invitations/{invitation_id}/accept", response_model=InvitationDecision, tags=["invitations"],
             summary="Accept an invitation and join with one of your habits",
             responses={**_AUTH, 409: _PROBLEM, 410: _PROBLEM})  # fmt: skip
def accept(
    invitation_id: uuid.UUID, body: JoinRequest, who: Caller, svc: Svc, token: Token
) -> InvitationDecision:
    return svc.decide(who, token, invitation_id, True, body.habit_id)


@router.post("/invitations/{invitation_id}/decline", response_model=InvitationDecision, tags=["invitations"],
             summary="Decline an invitation", responses={**_AUTH, 409: _PROBLEM, 410: _PROBLEM})  # fmt: skip
def decline(invitation_id: uuid.UUID, who: Caller, svc: Svc, token: Token) -> InvitationDecision:
    return svc.decide(who, token, invitation_id, False, None)
