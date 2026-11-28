"""HabitLoop Challenge Service entry point: communities, challenges, participation, leaderboard.

Run with: uvicorn hl_challenge.main:create_app --factory --port 8003 Progress is NOT written by the
API: it is derived by the event worker (``hl_challenge.worker``) from Activity lifecycle events
delivered to the local inbox. The API exposes no endpoint that accepts progress updates.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from habitloop_common.app_factory import create_service_app
from habitloop_common.auth import auth_settings_from
from habitloop_common.clock import SystemClock
from habitloop_common.config import SERVICES
from habitloop_common.database import Database
from habitloop_common.metrics import EmfMetrics

from .routes import router
from .service import ChallengeService
from .settings import ChallengeSettings
from .upstream import HttpUpstream, Upstream

SPEC = SERVICES["challenge"]


def create_app() -> FastAPI:
    settings = ChallengeSettings()
    db = Database(settings.db_url, "challenge.challenges") if settings.db_url else None
    auth_settings = auth_settings_from(settings)
    upstream: Upstream | None = (
        HttpUpstream(settings.activity_url, settings.user_url)
        if settings.activity_url and settings.user_url
        else None
    )

    checks = {
        "database": db.ready if db else (lambda: False),
        "verification_key": lambda: auth_settings is not None,
    }

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if db is not None:
            db.dispose()
        if isinstance(upstream, HttpUpstream):
            upstream.close()

    app = create_service_app(SPEC, settings, checks, lifespan=lifespan, has_business_api=True)
    metrics = EmfMetrics(SPEC.slug)
    app.state.metrics = metrics
    app.state.auth_settings = auth_settings  # independent verification: public key only
    app.state.clock = SystemClock()
    if db is not None:
        app.state.challenge_service = ChallengeService(db, app.state.clock, metrics, upstream)
    app.include_router(router)
    return app
