"""Authentication/authorization plumbing shared by every service (no business logic).

Tokens are ES256 JWTs issued by the User Service. This module only VERIFIES them: the algorithm is
pinned, signature/expiry/issuer/audience are validated, required claims must be present, and the
tenant identity handed to the rest of the service comes exclusively from a verified token.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import ServiceSettings
from .errors import AuthenticationError, ForbiddenError, ProblemError
from .logging import audit

ALGORITHM = "ES256"
ROLES = ("TENANT_ADMIN", "MEMBER")
_REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub", "tid", "role", "jti"]
_TENANT_OVERRIDE_HEADERS = ("x-tenant-id", "x-tenant")
_TENANT_OVERRIDE_QUERY = ("tenant_id", "tenant")


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. Built only from a verified token."""

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    token_id: str

    @property
    def is_admin(self) -> bool:
        return self.role == "TENANT_ADMIN"


@dataclass(frozen=True)
class AuthSettings:
    public_key_pem: str
    issuer: str
    audience: str
    leeway_seconds: int = 10


class TokenError(Exception):
    def __init__(self, reason: Literal["expired", "invalid"]) -> None:
        super().__init__(reason)
        self.reason = reason


def auth_settings_from(settings: ServiceSettings) -> AuthSettings | None:
    """Build verification settings from configuration (inline PEM or file); None if absent."""
    pem: str | None = None
    if settings.jwt_public_key_pem is not None:
        pem = settings.jwt_public_key_pem.get_secret_value()
    elif settings.jwt_public_key_file:
        path = Path(settings.jwt_public_key_file)
        if path.is_file():
            pem = path.read_text(encoding="utf-8")
    if not pem:
        return None
    return AuthSettings(pem, settings.jwt_issuer, settings.jwt_audience)


def verify_access_token(token: str, settings: AuthSettings) -> Principal:
    """Validate a token and return the Principal. Never trusts unverified claims."""
    try:
        claims = jwt.decode(
            token,
            settings.public_key_pem,
            algorithms=[ALGORITHM],  # pinned: rejects alg=none and HS*/RS* confusion
            audience=settings.audience,
            issuer=settings.issuer,
            leeway=settings.leeway_seconds,
            options={"require": _REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("invalid") from exc
    try:
        role = claims["role"]
        if role not in ROLES:
            raise ValueError("role")
        return Principal(
            user_id=uuid.UUID(str(claims["sub"])),
            tenant_id=uuid.UUID(str(claims["tid"])),
            role=role,
            token_id=str(claims["jti"]),
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise TokenError("invalid") from exc


_bearer = HTTPBearer(auto_error=False, description="Access token issued by the User Service")


def _metrics(request: Request):  # type: ignore[no-untyped-def]
    return getattr(request.app.state, "metrics", None)


def _deny(request: Request, reason: str, metric: str) -> None:
    sink = _metrics(request)
    if sink is not None:
        sink.emit(metric, Reason=reason)
    audit("auth.denied", reason=reason, path=request.url.path, method=request.method)


def get_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """FastAPI dependency: the verified caller, or a 401/403 problem response."""
    settings: AuthSettings | None = getattr(request.app.state, "auth_settings", None)
    if settings is None:
        raise ProblemError(
            503, "Service Unavailable", "Authentication is not configured", code="AUTH_UNCONFIGURED"
        )
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        _deny(request, "missing_token", "AuthFailure")
        raise AuthenticationError("Authentication required")
    try:
        principal = verify_access_token(credentials.credentials, settings)
    except TokenError as exc:
        _deny(request, f"token_{exc.reason}", "AuthFailure")
        if exc.reason == "expired":
            raise AuthenticationError("Token expired", code="TOKEN_EXPIRED") from exc
        raise AuthenticationError("Invalid token", code="TOKEN_INVALID") from exc

    # Tenant identity is taken from the token only; attempts to assert another one are rejected.
    asserted = [request.headers.get(h) for h in _TENANT_OVERRIDE_HEADERS]
    asserted += [request.query_params.get(q) for q in _TENANT_OVERRIDE_QUERY]
    for value in asserted:
        if value is not None and value.strip().lower() != str(principal.tenant_id):
            _deny(request, "tenant_override", "AuthorizationDenied")
            raise ForbiddenError("Tenant identity cannot be overridden", code="TENANT_OVERRIDE")
    request.state.principal = principal
    return principal


def require_role(*roles: str):  # type: ignore[no-untyped-def]
    """Dependency factory: the caller must hold one of ``roles``."""

    def dependency(request: Request, principal: Principal = Depends(get_principal)) -> Principal:
        if principal.role not in roles:
            _deny(request, "insufficient_role", "AuthorizationDenied")
            raise ForbiddenError("Insufficient role for this operation", code="INSUFFICIENT_ROLE")
        return principal

    return dependency


require_admin = require_role("TENANT_ADMIN")
