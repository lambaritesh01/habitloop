"""FastAPI application factory shared by the six services (plumbing only)."""

from __future__ import annotations

import logging
import re
import time
import uuid

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.types import Lifespan

from .checks import ReadinessCheck
from .config import ServiceSettings, ServiceSpec
from .errors import install_error_handlers
from .guard import enforce_local_aws_guard
from .logging import configure_logging, correlation_id_var

log = logging.getLogger("habitloop.http")
_CID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


def create_service_app(
    spec: ServiceSpec,
    settings: ServiceSettings,
    checks: dict[str, ReadinessCheck],
    lifespan: Lifespan[FastAPI] | None = None,
    *,
    has_business_api: bool = False,
) -> FastAPI:
    enforce_local_aws_guard()
    configure_logging(spec.slug, settings.env, settings.log_level)
    prefix = f"/api/{spec.slug}"

    app = FastAPI(
        title=spec.title,
        description=spec.description
        + ("" if has_business_api else " (Foundation: health/readiness only.)"),
        version=settings.version,
        openapi_url=f"{prefix}/openapi.json",
        docs_url=f"{prefix}/docs",
        redoc_url=None,
        openapi_tags=[{"name": "health", "description": "Liveness and readiness probes."}],
        lifespan=lifespan,
    )
    install_error_handlers(app)

    @app.middleware("http")
    async def correlation_and_access_log(request: Request, call_next):  # type: ignore[no-untyped-def]
        incoming = request.headers.get("x-correlation-id", "")
        cid = incoming if _CID_RE.match(incoming) else uuid.uuid4().hex
        token = correlation_id_var.set(cid)
        started = time.perf_counter()
        try:
            response: Response = await call_next(request)
        finally:
            elapsed = round((time.perf_counter() - started) * 1000, 1)
        response.headers["X-Correlation-ID"] = cid
        log.info(
            "request",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": elapsed,
            },
        )
        correlation_id_var.reset(token)
        return response

    router = APIRouter(prefix=f"{prefix}/health", tags=["health"])

    @router.get("/live", summary="Liveness probe")
    async def live() -> dict[str, str]:
        return {"status": "ok", "service": spec.slug, "version": settings.version}

    @router.get("/ready", summary="Readiness probe (checks real dependencies)")
    async def ready() -> JSONResponse:
        results: dict[str, str] = {}
        for name, check in checks.items():
            ok = await run_in_threadpool(check)
            results[name] = "ok" if ok else "unavailable"
        all_ok = all(v == "ok" for v in results.values())
        body = {
            "status": "ready" if all_ok else "not_ready",
            "service": spec.slug,
            "checks": results,
        }
        return JSONResponse(body, status_code=200 if all_ok else 503)

    app.include_router(router)
    return app
