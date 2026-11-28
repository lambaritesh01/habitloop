"""User Service business logic: registration, login, profile, tenant info, tenant invitations."""

from __future__ import annotations

import re
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from habitloop_common.auth import Principal
from habitloop_common.errors import AuthenticationError, ConflictError, ForbiddenError, ProblemError
from habitloop_common.logging import audit
from habitloop_common.metrics import Metrics
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, OperationalError

from .db import Database
from .schemas import (
    InviteCreated,
    InviteOut,
    JoinTenant,
    LoginRequest,
    MemberOut,
    NewTenant,
    RegisterRequest,
    RegisterResponse,
    TenantDetail,
    TenantOut,
    TokenResponse,
    UserOut,
)
from .security import PasswordService, TokenIssuer, email_digest, hash_token, new_invitation_token

# SQLSTATEs raised by the database layer (see migration 0002).
HL_INVITATION_INVALID = "HL001"
HL_INVITATION_EXPIRED = "HL002"
HL_INVITATION_REDEEMED = "HL003"
HL_NOT_ADMIN = "HL011"
PG_INSUFFICIENT_PRIVILEGE = "42501"


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def _constraint(exc: DBAPIError) -> str | None:
    return getattr(getattr(exc.orig, "diag", None), "constraint_name", None)


def make_slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "tenant"
    return f"{base}-{secrets.token_hex(3)}"


class UserService:
    def __init__(
        self, db: Database, passwords: PasswordService, issuer: TokenIssuer, metrics: Metrics
    ) -> None:
        self._db = db
        self._passwords = passwords
        self._issuer = issuer
        self._metrics = metrics

    # ------------------------------------------------------------------------------------------
    @contextmanager
    def _dependency_guard(self) -> Iterator[None]:
        try:
            yield
        except (OperationalError, InterfaceError) as exc:
            audit("dependency.error", dependency="database", error_type=type(exc).__name__)
            self._metrics.emit("DependencyError", Dependency="database")
            raise ProblemError(
                503,
                "Service Unavailable",
                "A required dependency is unavailable",
                code="DEPENDENCY",
            ) from exc

    def _registration_failed(self, reason: str, mode: str) -> None:
        audit("registration.failure", reason=reason, mode=mode)
        self._metrics.emit("RegistrationFailure", Reason=reason)

    # ---- registration -------------------------------------------------------------------------
    def register(self, req: RegisterRequest) -> RegisterResponse:
        mode = req.tenant.mode
        password_hash = self._passwords.hash(req.password)
        with self._dependency_guard():
            try:
                if isinstance(req.tenant, NewTenant):
                    tenant_id, user_id = self._register_new_tenant(req, req.tenant, password_hash)
                else:
                    tenant_id, user_id = self._register_with_invite(req, req.tenant, password_hash)
            except IntegrityError as exc:
                if _constraint(exc) == "users_email_normalized_key":
                    self._registration_failed("email_exists", mode)
                    raise ConflictError(
                        "An account with this email already exists", code="EMAIL_ALREADY_REGISTERED"
                    ) from exc
                raise
            except DBAPIError as exc:
                state = _sqlstate(exc)
                if state == HL_INVITATION_INVALID:
                    self._registration_failed("invitation_invalid", mode)
                    raise ProblemError(
                        400, "Bad Request", "Invalid invitation", code="INVITATION_INVALID"
                    ) from exc
                if state == HL_INVITATION_EXPIRED:
                    self._registration_failed("invitation_expired", mode)
                    raise ProblemError(
                        410, "Gone", "This invitation has expired", code="INVITATION_EXPIRED"
                    ) from exc
                if state == HL_INVITATION_REDEEMED:
                    self._registration_failed("invitation_redeemed", mode)
                    raise ConflictError(
                        "This invitation has already been used", code="INVITATION_REDEEMED"
                    ) from exc
                raise
            principal = Principal(
                user_id, tenant_id, "MEMBER" if mode == "join" else "TENANT_ADMIN", "-"
            )
            response = self._load_registration(principal)
        audit("registration.success", user_id=str(user_id), tenant_id=str(tenant_id), mode=mode)
        self._metrics.emit("RegistrationSuccess", Mode=mode)
        if mode == "join":
            audit("invitation.redeemed", user_id=str(user_id), tenant_id=str(tenant_id))
            self._metrics.emit("InvitationRedeemed")
        return response

    def _register_new_tenant(
        self, req: RegisterRequest, tenant: NewTenant, password_hash: str
    ) -> tuple[uuid.UUID, uuid.UUID]:
        for attempt in range(3):
            try:
                with self._db.system() as conn:
                    row = conn.execute(
                        text(
                            "SELECT out_tenant_id, out_user_id FROM users.register_new_tenant("
                            ":name, :slug, :email, :display_name, :password_hash, :timezone)"
                        ),
                        {
                            "name": tenant.name,
                            "slug": make_slug(tenant.name),
                            "email": req.email,
                            "display_name": req.display_name,
                            "password_hash": password_hash,
                            "timezone": req.timezone,
                        },
                    ).one()
                return row.out_tenant_id, row.out_user_id
            except IntegrityError as exc:
                if _constraint(exc) == "tenants_slug_key" and attempt < 2:
                    continue  # extremely unlikely slug collision: retry with a new suffix
                raise
        raise AssertionError("unreachable")  # pragma: no cover

    def _register_with_invite(
        self, req: RegisterRequest, invite: JoinTenant, password_hash: str
    ) -> tuple[uuid.UUID, uuid.UUID]:
        with self._db.system() as conn:
            row = conn.execute(
                text(
                    "SELECT out_tenant_id, out_user_id FROM users.register_with_invitation("
                    ":token_hash, :email, :display_name, :password_hash, :timezone)"
                ),
                {
                    "token_hash": hash_token(invite.invite_token),
                    "email": req.email,
                    "display_name": req.display_name,
                    "password_hash": password_hash,
                    "timezone": req.timezone,
                },
            ).one()
        return row.out_tenant_id, row.out_user_id

    def _load_registration(self, principal: Principal) -> RegisterResponse:
        with self._db.tenant(principal) as conn:
            user = (
                conn.execute(
                    text(
                        "SELECT id, tenant_id, email, display_name, role, timezone, created_at "
                        "FROM users.users WHERE id = :id"
                    ),
                    {"id": principal.user_id},
                )
                .mappings()
                .one()
            )
            tenant = (
                conn.execute(text("SELECT id, name, slug, created_at FROM users.tenants"))
                .mappings()
                .one()
            )
        return RegisterResponse(user=UserOut(**user), tenant=TenantOut(**tenant))

    # ---- login ----------------------------------------------------------
    def login(self, req: LoginRequest) -> TokenResponse:
        digest = email_digest(req.email)
        with self._dependency_guard():
            with self._db.system() as conn:
                row = conn.execute(
                    text("SELECT * FROM users.auth_get_login(:email)"), {"email": req.email}
                ).first()
            reason: str | None = None
            valid = False
            if row is None:
                self._passwords.dummy_verify(req.password)
                reason = "unknown_user"
            else:
                locked = row.out_locked_until is not None and row.out_locked_until > datetime.now(
                    UTC
                )
                if row.out_status != "ACTIVE":
                    self._passwords.dummy_verify(req.password)
                    reason = "inactive_user"
                elif locked:
                    self._passwords.dummy_verify(req.password)
                    reason = "account_locked"
                else:
                    valid = self._passwords.verify(row.out_password_hash, req.password)
                    reason = None if valid else "bad_password"
                    with self._db.system() as conn:
                        conn.execute(
                            text("SELECT users.auth_record_login(:uid, :ok)"),
                            {"uid": row.out_user_id, "ok": valid},
                        )
        if not valid or row is None:
            audit("login.failure", reason=reason, email_digest=digest)
            self._metrics.emit("AuthFailure", Reason=reason or "unknown")
            raise AuthenticationError("Invalid email or password", code="INVALID_CREDENTIALS")
        issued = self._issuer.issue(row.out_user_id, row.out_tenant_id, row.out_role)
        audit("login.success", user_id=str(row.out_user_id), tenant_id=str(row.out_tenant_id))
        self._metrics.emit("AuthSuccess")
        return TokenResponse(access_token=issued.access_token, expires_in=issued.expires_in)

    # ---- authenticated reads --------------------------------------------------------------------
    def me(self, principal: Principal) -> UserOut:
        with self._dependency_guard(), self._db.tenant(principal) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT id, tenant_id, email, display_name, role, timezone, created_at, "
                        "status "
                        "FROM users.users WHERE id = :id"
                    ),
                    {"id": principal.user_id},
                )
                .mappings()
                .first()
            )
        if row is None or row["status"] != "ACTIVE":
            audit("auth.denied", reason="account_unavailable", user_id=str(principal.user_id))
            self._metrics.emit("AuthFailure", Reason="account_unavailable")
            raise AuthenticationError("Account is not available", code="ACCOUNT_UNAVAILABLE")
        data: dict[str, Any] = {k: v for k, v in row.items() if k != "status"}
        return UserOut(**data)

    def tenant(self, principal: Principal) -> TenantDetail:
        with self._dependency_guard(), self._db.tenant(principal) as conn:
            row = (
                conn.execute(
                    text(
                        "SELECT t.id, t.name, t.slug, t.created_at, "
                        "(SELECT count(*) FROM users.users) AS member_count FROM users.tenants t"
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise AuthenticationError("Account is not available", code="ACCOUNT_UNAVAILABLE")
        return TenantDetail(**row, my_role=principal.role)  # type: ignore[arg-type]

    def members(self, principal: Principal) -> list[MemberOut]:
        with self._dependency_guard(), self._db.tenant(principal) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, display_name, email, role, status, created_at "
                        "FROM users.users ORDER BY created_at, id"
                    )
                )
                .mappings()
                .all()
            )
        return [MemberOut(**r) for r in rows]

    # ---- invitations ----------------------------------------------------
    def create_invite(self, principal: Principal) -> InviteCreated:
        token, token_hash = new_invitation_token()
        with self._dependency_guard():
            try:
                with self._db.tenant(principal) as conn:
                    row = conn.execute(
                        text(
                            "INSERT INTO users.tenant_invitations "
                            "(tenant_id, token_hash, created_by) "
                            "VALUES (:tenant_id, :token_hash, :created_by) RETURNING id, expires_at"
                        ),
                        {
                            "tenant_id": principal.tenant_id,
                            "token_hash": token_hash,
                            "created_by": principal.user_id,
                        },
                    ).one()
            except DBAPIError as exc:
                if _sqlstate(exc) in (HL_NOT_ADMIN, PG_INSUFFICIENT_PRIVILEGE):
                    audit("auth.denied", reason="invite_not_admin", user_id=str(principal.user_id))
                    self._metrics.emit("AuthorizationDenied", Reason="invite_not_admin")
                    raise ForbiddenError(
                        "Only an active tenant administrator can create invitations",
                        code="INSUFFICIENT_ROLE",
                    ) from exc
                raise
        audit("invitation.created", invitation_id=str(row.id), tenant_id=str(principal.tenant_id))
        self._metrics.emit("InvitationCreated")
        return InviteCreated(
            id=row.id,
            token=token,
            share_path=f"/register?invite={token}",
            expires_at=row.expires_at,
        )

    def list_invites(self, principal: Principal) -> list[InviteOut]:
        with self._dependency_guard(), self._db.tenant(principal) as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT id, created_by, created_at, expires_at, redeemed_by, "
                        "CASE WHEN redeemed_at IS NOT NULL THEN 'REDEEMED' "
                        "WHEN expires_at <= now() THEN 'EXPIRED' ELSE 'PENDING' END AS status "
                        "FROM users.tenant_invitations ORDER BY created_at DESC, id"
                    )
                )
                .mappings()
                .all()
            )
        return [InviteOut(**r) for r in rows]
