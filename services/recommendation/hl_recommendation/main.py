"""HabitLoop Recommendation Service entry point: deterministic schedule recommendations.

Run with: uvicorn hl_recommendation.main:create_app --factory --port 8006
Statistics come only from the Analytics ``recommendation-input`` contract; schedules change
only through the Activity API. The service holds no token-signing key and reads no other
service's tables.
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
from .service import RecommendationService
from .settings import RecommendationSettings
from .upstream import HttpUpstream, Upstream

SPEC = SERVICES["recommendation"]


def create_app(upstream: Upstream | None = None) -> FastAPI:
    settings = RecommendationSettings()
    db = Database(settings.db_url, "recommendation.recommendations") if settings.db_url else None
    auth_settings = auth_settings_from(settings)
    if upstream is None and settings.activity_url and settings.analytics_url:
        upstream = HttpUpstream(settings.activity_url, settings.analytics_url)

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
        app.state.recommendation_service = RecommendationService(
            db,
            app.state.clock,
            metrics,
            upstream,
            ttl_days=settings.ttl_days,
            cooldown_days=settings.cooldown_days,
        )
    app.include_router(router)
    return app
