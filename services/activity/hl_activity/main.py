"""HabitLoop Activity Service entry point: habits, schedule versions, occurrences, activity logging.

Run with: uvicorn hl_activity.main:create_app --factory --port 8002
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
from .service import ActivityService
from .settings import ActivitySettings

SPEC = SERVICES["activity"]


def create_app() -> FastAPI:
    settings = ActivitySettings()
    db = Database(settings.db_url, "activity.habits") if settings.db_url else None
    auth_settings = auth_settings_from(settings)

    checks = {
        "database": db.ready if db else (lambda: False),
        "verification_key": lambda: auth_settings is not None,
    }

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if db is not None:
            db.dispose()

    app = create_service_app(SPEC, settings, checks, lifespan=lifespan, has_business_api=True)
    metrics = EmfMetrics(SPEC.slug)
    app.state.metrics = metrics
    app.state.auth_settings = auth_settings  # independent verification: public key only
    app.state.clock = SystemClock()
    if db is not None:
        app.state.activity_service = ActivityService(db, app.state.clock, metrics)
    app.include_router(router)
    return app
