"""Consistent RFC 7807 ``application/problem+json`` error responses."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .logging import correlation_id_var

log = logging.getLogger("habitloop.errors")
PROBLEM_JSON = "application/problem+json"


def problem(
    status: int,
    title: str,
    detail: str | None = None,
    headers: dict[str, str] | None = None,
    **extra: object,
) -> JSONResponse:
    body: dict[str, object] = {
        "type": "about:blank",
        "title": title,
        "status": status,
        "correlation_id": correlation_id_var.get(),
    }
    if detail:
        body["detail"] = detail
    body.update(extra)
    return JSONResponse(body, status_code=status, media_type=PROBLEM_JSON, headers=headers)


class ProblemError(Exception):
    """Raise from any endpoint/dependency to produce a problem+json response."""

    def __init__(
        self,
        status: int,
        title: str,
        detail: str | None = None,
        *,
        code: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(f"{status} {title}")
        self.status = status
        self.title = title
        self.detail = detail
        self.code = code
        self.headers = headers


class AuthenticationError(ProblemError):
    def __init__(
        self, detail: str = "Authentication required", code: str = "AUTH_REQUIRED"
    ) -> None:
        super().__init__(
            401, "Unauthorized", detail, code=code, headers={"WWW-Authenticate": "Bearer"}
        )


class ForbiddenError(ProblemError):
    def __init__(self, detail: str = "Not permitted", code: str = "FORBIDDEN") -> None:
        super().__init__(403, "Forbidden", detail, code=code)


class ConflictError(ProblemError):
    def __init__(self, detail: str, code: str = "CONFLICT") -> None:
        super().__init__(409, "Conflict", detail, code=code)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def _problem(_: Request, exc: ProblemError) -> JSONResponse:
        extra: dict[str, object] = {"code": exc.code} if exc.code else {}
        return problem(exc.status, exc.title, exc.detail, headers=exc.headers, **extra)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return problem(exc.status_code, _title(exc.status_code), str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": [str(p) for p in e.get("loc", ())], "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return problem(422, "Validation failed", errors=errors)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error", extra={"error_type": type(exc).__name__})
        return problem(500, "Internal Server Error", "An unexpected error occurred.")


def _title(status: int) -> str:
    return {
        400: "Bad Request",
        401: "Unauthorized",
        403: "Forbidden",
        404: "Not Found",
        405: "Method Not Allowed",
        409: "Conflict",
        410: "Gone",
        422: "Unprocessable Entity",
        503: "Service Unavailable",
    }.get(status, "Error")
