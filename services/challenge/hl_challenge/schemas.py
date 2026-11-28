"""Request/response models for the Challenge Service.

Requests forbid unknown fields, so a client-supplied ``tenant_id`` / ``user_id`` is rejected with
422. Challenge responses never contain the owning tenant's id or the creator's id: only
``can_manage`` and the caller's own participation state are returned, which is all a public viewer
needs.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Name80 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=80)]
CommunityName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)
]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- communities
# ------------------------------------------------------------------------------------
class CommunityCreate(_Request):
    name: CommunityName
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = (
        None
    )

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"name": "Morning Runners", "description": "Early birds"}]},
    )


class CommunityOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    member_count: int
    is_member: bool
    my_role: Literal["OWNER", "MEMBER"] | None
    created_at: datetime


class MemberOut(BaseModel):
    user_id: uuid.UUID
    role: Literal["OWNER", "MEMBER"]
    joined_at: datetime


# ---- challenges
# -------------------------------------------------------------------------------------
def _check_dates(starts_on: date | None, ends_on: date | None) -> None:
    if starts_on and ends_on:
        if ends_on < starts_on:
            raise ValueError("ends_on must not be before starts_on")
        if (ends_on - starts_on).days > 365:
            raise ValueError("a challenge may last at most 366 days")


class ChallengeCreate(_Request):
    name: Name80
    description: Description | None = None
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_value: Annotated[
        int, Field(ge=1, le=1000, description="number of DONE occurrences to reach")
    ]
    starts_on: date
    ends_on: date
    community_id: uuid.UUID | None = None

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "name": "30 days of movement",
                    "description": "Do your habit on at least 20 of 30 days",
                    "visibility": "PUBLIC",
                    "target_value": 20,
                    "starts_on": "2026-12-01",
                    "ends_on": "2026-12-30",
                }
            ]
        },
    )

    @model_validator(mode="after")
    def _dates(self) -> ChallengeCreate:
        _check_dates(self.starts_on, self.ends_on)
        return self


class ChallengePatch(_Request):
    """Name and description may always change.

    The rules (target, dates, visibility, community) may change only while nobody has joined;
    afterwards the request is refused with 409 CHALLENGE_LOCKED.
    """

    name: Name80 | None = None
    description: Description | None = None
    visibility: Literal["PUBLIC", "PRIVATE"] | None = None
    target_value: Annotated[int, Field(ge=1, le=1000)] | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    community_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _shape(self) -> ChallengePatch:
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        for field in self.model_fields_set - {"description", "community_id"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        _check_dates(self.starts_on, self.ends_on)
        return self


class ChallengeOut(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "22222222-2222-4222-8222-222222222222",
                    "name": "30 days of movement",
                    "description": "Do your habit on at least 20 of 30 days",
                    "visibility": "PUBLIC",
                    "target_type": "COMPLETIONS",
                    "target_value": 20,
                    "starts_on": "2026-12-01",
                    "ends_on": "2026-12-30",
                    "status": "ACTIVE",
                    "phase": "RUNNING",
                    "participant_count": 12,
                    "community_id": None,
                    "can_manage": False,
                    "my_participation_status": "ACTIVE",
                    "my_invitation_id": None,
                }
            ]
        }
    )

    id: uuid.UUID
    name: str
    description: str | None
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_type: Literal["COMPLETIONS"]
    target_value: int
    starts_on: date
    ends_on: date
    status: Literal["ACTIVE", "CANCELLED"]
    phase: Literal["UPCOMING", "RUNNING", "ENDED", "CANCELLED"] = Field(
        description="Indicative (UTC date); eligibility uses each participant's own zone."
    )
    participant_count: int
    community_id: uuid.UUID | None
    can_manage: bool
    my_participation_status: Literal["ACTIVE", "COMPLETED", "LEFT"] | None
    my_invitation_id: uuid.UUID | None


# ---- participation
# ----------------------------------------------------------------------------------
class JoinRequest(_Request):
    habit_id: uuid.UUID

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [{"habit_id": "11111111-1111-4111-8111-111111111111"}]},
    )


class LedgerEntryOut(BaseModel):
    local_date: date
    counted: bool
    reason: Literal["COUNTED", "BEFORE_JOIN", "NOT_DONE"]
    status: Literal["DONE", "MISSED"]
    state_version: int


class ProgressOut(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "challenge_id": "22222222-2222-4222-8222-222222222222",
                    "participation_id": "33333333-3333-4333-8333-333333333333",
                    "habit_id": "11111111-1111-4111-8111-111111111111",
                    "status": "ACTIVE",
                    "progress": 1,
                    "target_value": 20,
                    "joined_at": "2026-12-01T09:00:00Z",
                    "completed_at": None,
                    "freeze_at": "2026-12-31T23:00:00Z",
                    "finalized": False,
                    "entries": [
                        {
                            "local_date": "2026-12-02",
                            "counted": True,
                            "reason": "COUNTED",
                            "status": "DONE",
                            "state_version": 2,
                        }
                    ],
                }
            ]
        }
    )

    challenge_id: uuid.UUID
    participation_id: uuid.UUID
    habit_id: uuid.UUID
    status: Literal["ACTIVE", "COMPLETED", "LEFT"]
    progress: int
    target_value: int
    joined_at: datetime
    completed_at: datetime | None
    freeze_at: datetime = Field(
        description="Instant after which no further state change is eligible"
    )
    finalized: bool
    entries: list[LedgerEntryOut]


class LeaderboardEntry(BaseModel):
    """The ONLY participant data visible to other users: alias, progress and rank."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"rank": 1, "alias": "Ada", "progress": 7, "is_me": False}]}
    )

    rank: int
    alias: str
    progress: int
    is_me: bool


# ---- invitations
# ------------------------------------------------------------------------------------
class InvitationCreate(_Request):
    invitee_user_id: uuid.UUID


class InvitationCreated(BaseModel):
    id: uuid.UUID
    challenge_id: uuid.UUID
    expires_at: datetime


class InvitationOut(BaseModel):
    id: uuid.UUID
    challenge_id: uuid.UUID
    challenge_name: str | None
    status: Literal["PENDING", "ACCEPTED", "DECLINED", "EXPIRED"]
    created_at: datetime
    expires_at: datetime


class InvitationDecision(BaseModel):
    result: Literal["ACCEPTED", "DECLINED"]
    participation_id: uuid.UUID | None
