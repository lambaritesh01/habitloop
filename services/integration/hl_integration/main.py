"""HabitLoop Integration Service entry point: partner connections and authenticated ingestion.

Run with: uvicorn hl_integration.main:create_app --factory --port 8004 Normalisation is NOT done
here: the ingestion endpoint persists the raw event and its outbox record atomically; the outbox
relay and the Lambda handler (``hl_integration.lambda_handler``) do the rest asynchronously.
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
from .service import IntegrationService
from .settings import IntegrationSettings
from .upstream import HabitLookup, HttpHabitLookup

SPEC = SERVICES["integration"]


def create_app() -> FastAPI:
    settings = IntegrationSettings()
    db = Database(settings.db_url, "integration.connections") if settings.db_url else None
    auth_settings = auth_settings_from(settings)
    habits: HabitLookup | None = (
        HttpHabitLookup(settings.activity_url) if settings.activity_url else None
    )

    checks = {
        "database": db.ready if db else (lambda: False),
        "verification_key": lambda: auth_settings is not None,
        "partner_signing_key": lambda: settings.master_key() is not None,
    }

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if db is not None:
            db.dispose()
        if isinstance(habits, HttpHabitLookup):
            habits.close()

    app = create_service_app(SPEC, settings, checks, lifespan=lifespan, has_business_api=True)
    metrics = EmfMetrics(SPEC.slug)
    app.state.metrics = metrics
    app.state.auth_settings = auth_settings
    app.state.clock = SystemClock()
    if db is not None:
        app.state.integration_service = IntegrationService(
            db, app.state.clock, metrics, settings, habits
        )
    app.include_router(router)
    return app
