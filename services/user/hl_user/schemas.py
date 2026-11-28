"""Request/response models.

Requests forbid unknown fields, so a client-supplied ``tenant_id`` (or any other unexpected field)
is rejected with 422 instead of being silently ignored.
"""

from __future__ import annotations

import re
import uuid
import zoneinfo
from datetime import datetime
from functools import cache
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@cache
def _timezones() -> frozenset[str]:
    return frozenset(zoneinfo.available_timezones())


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class NewTenant(StrictModel):
    mode: Literal["create"]
    name: str = Field(min_length=2, max_length=80, description="Tenant (organisation) name")

    @field_validator("name")
    @classmethod
    def _clean_name(cls, v: str) -> str:
        v = v.strip()
        if not 2 <= len(v) <= 80 or _CONTROL_RE.search(v):
            raise ValueError("name must be 2-80 characters without control characters")
        return v


class JoinTenant(StrictModel):
    mode: Literal["join"]
    invite_token: str = Field(
        min_length=20, max_length=200, description="Single-use invitation token"
    )


class RegisterRequest(StrictModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=128, description="12-128 characters")
    display_name: str = Field(min_length=2, max_length=30)
    timezone: str = Field(description="IANA time zone, e.g. Europe/Berlin")
    tenant: Annotated[NewTenant | JoinTenant, Field(discriminator="mode")]

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if len(v) > 254 or not _EMAIL_RE.match(v):
            raise ValueError("must be a valid email address")
        return v

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, v: str) -> str:
        v = v.strip()
        if not 2 <= len(v) <= 30:
            raise ValueError("display_name must be 2-30 characters")
        if "@" in v or _CONTROL_RE.search(v):
            raise ValueError("display_name must not contain '@' or control characters")
        return v

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, v: str) -> str:
        if v not in _timezones():
            raise ValueError("must be a valid IANA time zone")
        return v


class LoginRequest(StrictModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    display_name: str
    role: Literal["TENANT_ADMIN", "MEMBER"]
    timezone: str
    created_at: datetime


class TenantOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    created_at: datetime


class TenantDetail(TenantOut):
    member_count: int
    my_role: Literal["TENANT_ADMIN", "MEMBER"]


class RegisterResponse(BaseModel):
    user: UserOut
    tenant: TenantOut


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105
    expires_in: int = Field(description="Seconds until the token expires")


class MemberOut(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str
    role: Literal["TENANT_ADMIN", "MEMBER"]
    status: Literal["ACTIVE", "INACTIVE"]
    created_at: datetime


class InviteCreated(BaseModel):
    id: uuid.UUID
    token: str = Field(
        description="Shown ONCE. Share it with the invitee; it cannot be retrieved again."
    )
    share_path: str = Field(description="Relative registration link carrying the token")
    expires_at: datetime


class InviteOut(BaseModel):
    id: uuid.UUID
    created_by: uuid.UUID
    created_at: datetime
    expires_at: datetime
    status: Literal["PENDING", "REDEEMED", "EXPIRED"]
    redeemed_by: uuid.UUID | None = None
