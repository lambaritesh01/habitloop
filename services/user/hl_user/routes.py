"""User Service HTTP API (``/api/user/v1``)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from habitloop_common.auth import Principal, get_principal, require_admin
from habitloop_common.errors import ProblemError

from .schemas import (
    InviteCreated,
    InviteOut,
    LoginRequest,
    MemberOut,
    RegisterRequest,
    RegisterResponse,
    TenantDetail,
    TokenResponse,
    UserOut,
)
from .service import UserService

router = APIRouter(prefix="/api/user/v1")

_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant override attempt or insufficient role"},
}


def _service(request: Request) -> UserService:
    service: UserService | None = getattr(request.app.state, "user_service", None)
    if service is None:  # database or signing key not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


Svc = Annotated[UserService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]
Admin = Annotated[Principal, Depends(require_admin)]


@router.post(
    "/auth/register",
    status_code=201,
    response_model=RegisterResponse,
    tags=["auth"],
    summary="Register a user by creating a tenant or by redeeming a tenant invitation",
    responses={
        400: {**_PROBLEM, "description": "Invalid invitation token (INVITATION_INVALID)"},
        409: {
            **_PROBLEM,
            "description": "Email already registered (EMAIL_ALREADY_REGISTERED) or "
            "invitation already used (INVITATION_REDEEMED)",
        },
        410: {**_PROBLEM, "description": "Invitation expired after 7 days (INVITATION_EXPIRED)"},
        422: {
            **_PROBLEM,
            "description": "Validation failed (also for unknown fields such as tenant_id)",
        },
    },
)
def register(body: RegisterRequest, svc: Svc) -> RegisterResponse:
    return svc.register(body)


@router.post(
    "/auth/login",
    response_model=TokenResponse,
    tags=["auth"],
    summary="Exchange credentials for a short-lived access token",
    responses={401: {**_PROBLEM, "description": "Invalid email or password (generic by design)"}},
)
def login(body: LoginRequest, svc: Svc) -> TokenResponse:
    return svc.login(body)


@router.get(
    "/users/me",
    response_model=UserOut,
    tags=["users"],
    summary="Profile of the authenticated user",
    responses=_AUTH_ERRORS,
)
def me(principal: Caller, svc: Svc) -> UserOut:
    return svc.me(principal)


@router.get(
    "/tenants/me",
    response_model=TenantDetail,
    tags=["tenants"],
    summary="The authenticated user's tenant (resolved from the token, never from the request)",
    responses=_AUTH_ERRORS,
)
def tenant(principal: Caller, svc: Svc) -> TenantDetail:
    return svc.tenant(principal)


@router.get(
    "/tenants/me/members",
    response_model=list[MemberOut],
    tags=["tenants"],
    summary="Members of the tenant (administrators only)",
    responses=_AUTH_ERRORS,
)
def members(principal: Admin, svc: Svc) -> list[MemberOut]:
    return svc.members(principal)


@router.post(
    "/tenants/me/invites",
    status_code=201,
    response_model=InviteCreated,
    tags=["tenants"],
    summary="Create a single-use tenant invitation valid for 7 days (administrators only)",
    responses=_AUTH_ERRORS,
)
def create_invite(principal: Admin, svc: Svc) -> InviteCreated:
    return svc.create_invite(principal)


@router.get(
    "/tenants/me/invites",
    response_model=list[InviteOut],
    tags=["tenants"],
    summary="Invitations of the tenant, without secrets (administrators only)",
    responses=_AUTH_ERRORS,
)
def list_invites(principal: Admin, svc: Svc) -> list[InviteOut]:
    return svc.list_invites(principal)
