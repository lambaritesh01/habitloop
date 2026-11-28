"""Integration Service business logic: partner connections, habit mapping, authenticated ingestion, history.

Atomic rules live in PostgreSQL functions (migration 0002). This layer verifies the partner HMAC, validates the
caller's habit through the Activity API, derives (never stores) signing secrets, and maps database errors to
problem responses. Tenant and user identity come only from the verified JWT (user endpoints) or from the trusted
connection row (partner ingestion); a partner payload is never trusted for identity.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from habitloop_common.auth import Principal
from habitloop_common.clock import Clock
from habitloop_common.database import Database
from habitloop_common.errors import ProblemError
from habitloop_common.logging import audit, correlation_id_var
from habitloop_common.metrics import Metrics
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from .schemas import (
    ConnectionCreated,
    ConnectionOut,
    EventOut,
    IngestAccepted,
    PartnerOut,
)
from .security import derive_secret, verify
from .settings import IntegrationSettings
from .upstream import HabitLookup

DB_ERRORS: dict[str, tuple[int, str, str]] = {
    "HL401": (422, "UNKNOWN_PARTNER", "The partner is unknown or disabled"),
    "HL402": (404, "NOT_FOUND", "Not found"),
    "HL403": (409, "CONNECTION_INACTIVE", "The connection is not active"),
    "HL405": (409, "CONNECTION_EXISTS", "An active connection to this partner already exists"),
    "HL406": (422, "HABIT_REQUIRED", "A verified habit is required"),
    "HL410": (
        409,
        "EVENT_ID_CONFLICT",
        "The external event id was already used with different content",
    ),
    "HL411": (409, "NO_HABIT_MAPPED", "The connection is not associated with a habit yet"),
}
_TITLES = {
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    422: "Unprocessable Entity",
}
_CONNECTION_COLUMNS = "id, partner_code, status, habit_id, habit_unit, habit_target, created_at, mapped_at, revoked_at"
_EVENT_COLUMNS = (
    "id, connection_id, habit_id, external_event_id, status, outcome_code, attempts, ingested_at,"
    " processed_at, activity_status"
)


def _unauthorized(code: str, detail: str) -> ProblemError:
    return ProblemError(401, "Unauthorized", detail, code=code)


def canonical_hash(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class IntegrationService:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        metrics: Metrics,
        settings: IntegrationSettings,
        habits: HabitLookup | None = None,
    ) -> None:
        self._db = db
        self._clock = clock
        self._metrics = metrics
        self._settings = settings
        self._habits = habits
        self._master = settings.master_key()

    @property
    def max_body_bytes(self) -> int:
        return self._settings.max_body_bytes

    @contextmanager
    def _guard(self) -> Iterator[None]:
        try:
            yield
        except DBAPIError as exc:
            state = getattr(
                exc.orig, "sqlstate", None
            )  # classify by SQLSTATE before the exception type
            if state in DB_ERRORS:
                status, code, message = DB_ERRORS[state]
                raise ProblemError(status, _TITLES[status], message, code=code) from exc
            if isinstance(exc, OperationalError | InterfaceError):
                audit("dependency.error", dependency="database", error_type=type(exc).__name__)
                self._metrics.emit("DependencyError", Dependency="database")
                raise ProblemError(
                    503,
                    "Service Unavailable",
                    "A required dependency is unavailable",
                    code="DEPENDENCY",
                ) from exc
            raise

    def _need_master(self) -> bytes:
        if self._master is None:  # fail closed: no signing secret can be derived or verified
            raise ProblemError(
                503,
                "Service Unavailable",
                "Partner signing is not configured",
                code="NOT_CONFIGURED",
            )
        return self._master

    # ---- partners and connections (JWT-authenticated) -------------------------------------------
    def list_partners(self, who: Principal) -> list[PartnerOut]:
        with self._guard(), self._db.tenant(who) as conn:
            rows = conn.execute(
                text(
                    "SELECT code, display_name, description, signature_scheme, max_payload_bytes"
                    " FROM integration.partners WHERE status = 'ACTIVE' ORDER BY code"
                )
            ).mappings()
            return [PartnerOut(**dict(r)) for r in rows]

    def create_connection(self, who: Principal, partner_code: str) -> ConnectionCreated:
        master = self._need_master()
        with self._guard(), self._db.tenant(who) as conn:
            row = conn.execute(
                text("SELECT out_id, out_key_version FROM integration.create_connection(:p, :now)"),
                {"p": partner_code, "now": self._clock.now()},
            ).one()
            connection_id, version = row[0], row[1]
            out = self._connection(conn, connection_id)
            audit("connection.created", connection_id=str(connection_id), partner=partner_code)
        secret = derive_secret(master, connection_id, version)
        return ConnectionCreated(**out.model_dump(), key_id=connection_id, signing_secret=secret)

    def _connection(self, conn: Connection, connection_id: uuid.UUID) -> ConnectionOut:
        row = (
            conn.execute(
                text(f"SELECT {_CONNECTION_COLUMNS} FROM integration.connections WHERE id = :id"),  # noqa: S608
                {"id": connection_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
        return ConnectionOut(**dict(row))

    def list_connections(self, who: Principal) -> list[ConnectionOut]:
        with self._guard(), self._db.tenant(who) as conn:
            rows = conn.execute(
                text(
                    f"SELECT {_CONNECTION_COLUMNS} FROM integration.connections ORDER BY created_at DESC"  # noqa: S608
                )
            ).mappings()
            return [ConnectionOut(**dict(r)) for r in rows]

    def get_connection(self, who: Principal, connection_id: uuid.UUID) -> ConnectionOut:
        with self._guard(), self._db.tenant(who) as conn:
            return self._connection(conn, connection_id)

    def map_habit(
        self, who: Principal, token: str, connection_id: uuid.UUID, habit_id: uuid.UUID
    ) -> ConnectionOut:
        if self._habits is None:
            raise ProblemError(
                503, "Service Unavailable", "The service is not configured", code="NOT_CONFIGURED"
            )
        with self._guard(), self._db.tenant(who) as conn:
            self._connection(
                conn, connection_id
            )  # 404 for anyone else's connection, before any upstream call
        info = self._habits.habit(token, habit_id)
        if info is None:  # Activity answers 404 for another user's / tenant's habit
            raise ProblemError(404, "Not Found", "Habit not found", code="HABIT_NOT_FOUND")
        if info.status != "ACTIVE":
            raise ProblemError(409, "Conflict", "The habit is archived", code="HABIT_ARCHIVED")
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT integration.map_habit(:c, :h, :u, :t, :now)"),
                {
                    "c": connection_id,
                    "h": info.id,
                    "u": info.unit,
                    "t": info.target_value,
                    "now": self._clock.now(),
                },
            )
            audit(
                "connection.habit_mapped", connection_id=str(connection_id), habit_id=str(info.id)
            )
            return self._connection(conn, connection_id)

    def disconnect(self, who: Principal, connection_id: uuid.UUID) -> ConnectionOut:
        with self._guard(), self._db.tenant(who) as conn:
            conn.execute(
                text("SELECT integration.disconnect_connection(:c, :now)"),
                {"c": connection_id, "now": self._clock.now()},
            )
            audit("connection.revoked", connection_id=str(connection_id))
            return self._connection(conn, connection_id)

    # ---- event history (the caller's own events only, by RLS) -----------------------------------
    def list_events(
        self, who: Principal, connection_id: uuid.UUID | None, status: str | None, limit: int
    ) -> list[EventOut]:
        with self._guard(), self._db.tenant(who) as conn:
            rows = conn.execute(
                text(
                    f"SELECT {_EVENT_COLUMNS} FROM integration.raw_events"  # noqa: S608
                    " WHERE (CAST(:c AS uuid) IS NULL OR connection_id = :c)"
                    " AND (CAST(:s AS text) IS NULL OR status = :s)"
                    " ORDER BY ingested_at DESC, id LIMIT :l"
                ),
                {"c": connection_id, "s": status, "l": limit},
            ).mappings()
            return [EventOut(**dict(r)) for r in rows]

    def get_event(self, who: Principal, event_id: uuid.UUID) -> EventOut:
        with self._guard(), self._db.tenant(who) as conn:
            row = (
                conn.execute(
                    text(f"SELECT {_EVENT_COLUMNS} FROM integration.raw_events WHERE id = :id"),  # noqa: S608
                    {"id": event_id},
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ProblemError(404, "Not Found", "Not found", code="NOT_FOUND")
            return EventOut(**dict(row))

    # ---- partner ingestion (HMAC-authenticated, no JWT) ------------------------------------------
    def ingest(
        self, key_id: str | None, timestamp: str | None, signature: str | None, body: bytes
    ) -> tuple[IngestAccepted, bool]:
        """Authenticate the partner, persist the raw event and its outbox record atomically.
        Returns (result, created)."""
        master = self._need_master()
        now = self._clock.now()
        try:
            connection_id = uuid.UUID(key_id or "")
            ts = int(timestamp or "")
        except ValueError:
            raise _unauthorized("INVALID_SIGNATURE", "Invalid partner credentials") from None
        if abs(now.timestamp() - ts) > self._settings.signature_skew_seconds:
            # a transport freshness check only: unrelated to the (possibly old) activity time in the body
            raise _unauthorized(
                "TIMESTAMP_OUT_OF_WINDOW", "The request timestamp is outside the allowed window"
            )
        with self._guard(), self._db.system() as conn:
            known = conn.execute(
                text(
                    "SELECT out_status, out_key_version FROM integration.ingest_get_connection(:c)"
                ),
                {"c": connection_id},
            ).first()
        # one generic answer for "unknown key" and "bad signature": no oracle for key ids
        version = known[1] if known else 1
        secret = derive_secret(master, connection_id, version)
        if not verify(secret, ts, body, signature or "") or known is None:
            audit("ingest.rejected", reason="signature", connection_id=str(connection_id))
            self._metrics.emit("IngestRejected", Reason="signature")
            raise _unauthorized("INVALID_SIGNATURE", "Invalid partner credentials")
        if known[0] != "ACTIVE":
            audit("ingest.rejected", reason="inactive", connection_id=str(connection_id))
            self._metrics.emit("IngestRejected", Reason="inactive")
            raise ProblemError(
                403, "Forbidden", "The connection is not active", code="CONNECTION_INACTIVE"
            )
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            raise ProblemError(
                400, "Bad Request", "The body is not valid JSON", code="INVALID_PAYLOAD"
            ) from None
        external_id = payload.get("event_id") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or not isinstance(external_id, str)
            or not (
                6 <= len(external_id) <= 64 and all(c.isalnum() or c in "._:-" for c in external_id)
            )
        ):
            raise ProblemError(
                422,
                "Unprocessable Entity",
                "event_id (6-64 URL-safe characters) is required",
                code="INVALID_EVENT_ID",
            )
        with self._guard(), self._db.system() as conn:
            row = conn.execute(
                text(
                    "SELECT out_raw_event_id, out_duplicate, out_status FROM integration.ingest_event("
                    ":c, :e, CAST(:p AS jsonb), :h, :now, :corr)"
                ),
                {
                    "c": connection_id,
                    "e": external_id,
                    "p": json.dumps(payload, separators=(",", ":")),
                    "h": canonical_hash(payload),
                    "now": now,
                    "corr": correlation_id_var.get(),
                },
            ).one()
        if row[2] == "CONFLICT":  # raised after the commit so the conflict evidence is kept
            audit("ingest.rejected", reason="conflict", connection_id=str(connection_id))
            self._metrics.emit("IngestRejected", Reason="conflict")
            raise ProblemError(
                409,
                "Conflict",
                "The external event id was already used with different content",
                code="EVENT_ID_CONFLICT",
            )
        audit("ingest.accepted", connection_id=str(connection_id), duplicate=bool(row[1]))
        self._metrics.emit("IngestAccepted", Duplicate=str(bool(row[1])).lower())
        return IngestAccepted(raw_event_id=row[0], status=row[2], duplicate=bool(row[1])), not row[
            1
        ]
