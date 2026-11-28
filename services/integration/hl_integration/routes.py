"""Integration Service HTTP API (``/api/integration/v1``).

User endpoints need a verified Bearer token and only ever see the caller's own connections and events. The partner
endpoint ``POST /partners/habitloop-connect/events`` is authenticated by an HMAC signature over the exact body
(see ``hl_integration.security``) and takes tenant, user and habit from the trusted connection record only.
There is no endpoint that writes activity logs, replays events or accepts normalised events.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from habitloop_common.auth import Principal, get_principal
from habitloop_common.errors import ProblemError
from starlette.concurrency import run_in_threadpool

from .schemas import (
    ConnectionCreate,
    ConnectionCreated,
    ConnectionOut,
    EventOut,
    HabitMap,
    IngestAccepted,
    PartnerOut,
)
from .service import IntegrationService

router = APIRouter(prefix="/api/integration/v1")

_PROBLEM: dict[str, Any] = {"description": "RFC 7807 problem+json"}
_AUTH: dict[int | str, dict[str, Any]] = {
    401: {**_PROBLEM, "description": "Missing, invalid or expired access token"},
    403: {**_PROBLEM, "description": "Tenant/user override attempt"},
    404: {**_PROBLEM, "description": "Not found (also for other users' resources)"},
}
_PARTNER_ERRORS: dict[int | str, dict[str, Any]] = {
    400: {**_PROBLEM, "description": "Body is not valid JSON"},
    401: {
        **_PROBLEM,
        "description": "Missing/invalid signature, unknown key id or stale timestamp",
    },
    403: {**_PROBLEM, "description": "The connection is revoked/inactive"},
    409: {
        **_PROBLEM,
        "description": "No habit mapped, or the event id was reused with different content",
    },
    413: {**_PROBLEM, "description": "Body larger than the partner limit"},
    422: {**_PROBLEM, "description": "event_id missing or malformed"},
}


def _service(request: Request) -> IntegrationService:
    service: IntegrationService | None = getattr(request.app.state, "integration_service", None)
    if service is None:  # database not configured: fail closed
        raise ProblemError(
            503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
        )
    return service


def _token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:] if header[:7].lower() == "bearer " else ""


Svc = Annotated[IntegrationService, Depends(_service)]
Caller = Annotated[Principal, Depends(get_principal)]
Token = Annotated[str, Depends(_token)]


@router.get("/partners", response_model=list[PartnerOut], tags=["partners"],
            summary="Supported (simulated) partners", responses=_AUTH)  # fmt: skip
def list_partners(who: Caller, svc: Svc) -> list[PartnerOut]:
    return svc.list_partners(who)


@router.post("/connections", status_code=201, response_model=ConnectionCreated, tags=["connections"],
             summary="Connect a partner; the signing secret is returned ONCE",
             responses={**_AUTH, 409: _PROBLEM, 422: _PROBLEM, 503: _PROBLEM})  # fmt: skip
def create_connection(body: ConnectionCreate, who: Caller, svc: Svc) -> ConnectionCreated:
    return svc.create_connection(who, body.partner_code)


@router.get("/connections", response_model=list[ConnectionOut], tags=["connections"],
            summary="Your partner connections", responses=_AUTH)  # fmt: skip
def list_connections(who: Caller, svc: Svc) -> list[ConnectionOut]:
    return svc.list_connections(who)


@router.get("/connections/{connection_id}", response_model=ConnectionOut, tags=["connections"],
            summary="One of your connections", responses=_AUTH)  # fmt: skip
def get_connection(connection_id: uuid.UUID, who: Caller, svc: Svc) -> ConnectionOut:
    return svc.get_connection(who, connection_id)


@router.put("/connections/{connection_id}/habit", response_model=ConnectionOut, tags=["connections"],
            summary="Associate the connection with one of YOUR active habits",
            responses={**_AUTH, 409: _PROBLEM, 422: _PROBLEM, 503: _PROBLEM})  # fmt: skip
def map_habit(
    connection_id: uuid.UUID, body: HabitMap, who: Caller, svc: Svc, token: Token
) -> ConnectionOut:
    return svc.map_habit(who, token, connection_id, body.habit_id)


@router.post("/connections/{connection_id}/disconnect", response_model=ConnectionOut, tags=["connections"],
             summary="Revoke the connection (idempotent); later events are refused", responses=_AUTH)  # fmt: skip
def disconnect(connection_id: uuid.UUID, who: Caller, svc: Svc) -> ConnectionOut:
    return svc.disconnect(who, connection_id)


@router.get("/events", response_model=list[EventOut], tags=["events"],
            summary="Processing history of your integration events", responses=_AUTH)  # fmt: skip
def list_events(
    who: Caller,
    svc: Svc,
    connection_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[
        Literal["RECEIVED", "PROCESSED", "REJECTED", "RETRY", "DEAD"] | None, Query()
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[EventOut]:
    return svc.list_events(who, connection_id, status, limit)


@router.get("/events/{event_id}", response_model=EventOut, tags=["events"],
            summary="One of your integration events", responses=_AUTH)  # fmt: skip
def get_event(event_id: uuid.UUID, who: Caller, svc: Svc) -> EventOut:
    return svc.get_event(who, event_id)


async def _bounded_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise ProblemError(
            413, "Payload Too Large", "The body is too large", code="PAYLOAD_TOO_LARGE"
        )
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():  # also bounds chunked uploads without a Content-Length
        total += len(chunk)
        if total > limit:
            raise ProblemError(
                413, "Payload Too Large", "The body is too large", code="PAYLOAD_TOO_LARGE"
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/partners/habitloop-connect/events", status_code=202, response_model=IngestAccepted,
             tags=["ingestion"], summary="Partner event ingestion (HMAC-signed, no JWT)",
             description="Headers: `X-HL-Key-Id` (connection id), `X-HL-Timestamp` (unix seconds, +-300 s), "
             "`X-HL-Signature` (`v1=` + hex HMAC-SHA256 of `v1:<timestamp>.` + the exact body). The body must be a JSON "
             "object with a unique `event_id`; business validation happens asynchronously. 202 = stored; "
             "200 = identical duplicate of an earlier event.",
             responses={200: {"description": "Identical duplicate; nothing new created"}, **_PARTNER_ERRORS})  # fmt: skip
async def ingest_event(
    request: Request,
    response: Response,
    svc: Svc,
    key_id: Annotated[str | None, Header(alias="X-HL-Key-Id")] = None,
    timestamp: Annotated[str | None, Header(alias="X-HL-Timestamp")] = None,
    signature: Annotated[str | None, Header(alias="X-HL-Signature")] = None,
) -> IngestAccepted:
    body = await _bounded_body(request, svc.max_body_bytes)
    result, created = await run_in_threadpool(svc.ingest, key_id, timestamp, signature, body)
    if not created:
        response.status_code = 200
    return result
