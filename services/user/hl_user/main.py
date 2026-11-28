"""HabitLoop User Service entry point: authentication, tenants and tenant invitations.

Run with: uvicorn hl_user.main:create_app --factory --port 8001
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from habitloop_common.app_factory import create_service_app
from habitloop_common.auth import AuthSettings, auth_settings_from
from habitloop_common.config import SERVICES
from habitloop_common.metrics import EmfMetrics

from .db import Database
from .routes import router
from .security import PasswordService, TokenIssuer, load_private_key_pem, public_pem_from_private
from .service import UserService
from .settings import UserSettings

SPEC = SERVICES["user"]


def create_app() -> FastAPI:
    settings = UserSettings()
    private_pem = load_private_key_pem(settings)
    db = Database(settings.db_url) if settings.db_url else None

    checks = {
        "database": db.ready if db else (lambda: False),
        "signing_key": lambda: private_pem is not None,
    }

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if db is not None:
            db.dispose()  # release pooled connections on shutdown

    app = create_service_app(SPEC, settings, checks, lifespan=lifespan, has_business_api=True)
    metrics = EmfMetrics(SPEC.slug)
    app.state.metrics = metrics

    # Verification key: explicit public key if configured, otherwise derived from the signing key.
    auth_settings: AuthSettings | None = auth_settings_from(settings)
    if auth_settings is None and private_pem is not None:
        auth_settings = AuthSettings(
            public_pem_from_private(private_pem), settings.jwt_issuer, settings.jwt_audience
        )
    app.state.auth_settings = auth_settings

    if db is not None and private_pem is not None:
        issuer = TokenIssuer(
            private_pem,
            settings.jwt_issuer,
            settings.jwt_audience,
            settings.access_token_ttl_seconds,
        )
        app.state.user_service = UserService(db, PasswordService(settings), issuer, metrics)
    app.include_router(router)
    return app
