"""HabitLoop Analytics Service entry point: authenticated, read-only analytics (DynamoDB).

Run with: uvicorn hl_analytics.main:create_app --factory --port 8005 Events are consumed by
``hl_analytics.consumer`` (a separate process reading the local queue), never over HTTP.
"""

from __future__ import annotations

from fastapi import FastAPI
from habitloop_common.app_factory import create_service_app
from habitloop_common.auth import auth_settings_from
from habitloop_common.checks import dynamodb_check
from habitloop_common.clock import SystemClock
from habitloop_common.config import SERVICES
from habitloop_common.guard import cloud_mode
from habitloop_common.metrics import EmfMetrics

from .aws import dynamodb_client
from .projector import Projector
from .routes import router
from .service import AnalyticsService
from .settings import AnalyticsSettings
from .store import Store

SPEC = SERVICES["analytics"]


def create_app() -> FastAPI:
    settings = AnalyticsSettings()
    auth_settings = auth_settings_from(settings)
    checks = {
        "dynamodb": dynamodb_check(settings),
        "verification_key": lambda: auth_settings is not None,
    }
    app = create_service_app(SPEC, settings, checks, has_business_api=True)
    metrics = EmfMetrics(SPEC.slug)
    app.state.metrics = metrics
    app.state.auth_settings = auth_settings  # independent verification: public key only
    app.state.clock = SystemClock()
    if settings.dynamodb_endpoint or cloud_mode():
        store = Store(dynamodb_client(settings.dynamodb_endpoint), settings.dynamodb_table)
        projector = Projector(store, app.state.clock, metrics)
        app.state.analytics_service = AnalyticsService(
            store, app.state.clock, metrics, projector, settings.min_cohort_size
        )
    app.include_router(router)
    return app
