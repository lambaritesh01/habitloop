"""Transport boundary between an outbox relay and its consumers (ADR-006).

The relay only knows the :class:`Transport` protocol: ``deliver`` returns normally ONLY when the
destination has durably accepted the envelope, otherwise it raises :class:`DeliveryError`. A future
EventBridge adapter implements the same protocol (``PutEvents`` -> success only on
``FailedEntryCount == 0``).

:class:`PostgresInboxTransport` is the LOCAL adapter: it calls one narrow SECURITY DEFINER function
owned by the consumer's schema, which writes an idempotent inbox row (the local stand-in for an SQS
queue). Delivering through it proves local at-least-once delivery only; it says nothing about
EventBridge, SQS or IAM.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .clock import Clock
from .database import Database

_FUNCTION_RE = re.compile(r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")


class DeliveryError(Exception):
    """The destination did not accept the envelope. The message never contains payload data."""


class Transport(Protocol):
    name: str

    def deliver(self, envelope: dict[str, Any]) -> str:
        """Hand over one envelope; returns a short status. Raises DeliveryError on any failure."""


class PostgresInboxTransport:
    name = "local-inbox"

    def __init__(self, db: Database, function: str, clock: Clock) -> None:
        if not _FUNCTION_RE.match(function):
            raise ValueError("function must be 'schema.name'")
        self._db = db
        self._function = function
        self._clock = clock

    def deliver(self, envelope: dict[str, Any]) -> str:
        try:
            with self._db.system() as conn:
                result = conn.execute(
                    text(f"SELECT {self._function}(CAST(:e AS jsonb), :now)"),
                    {"e": json.dumps(envelope, separators=(",", ":")), "now": self._clock.now()},
                ).scalar_one()
                return str(result)
        except DBAPIError as exc:
            state = getattr(exc.orig, "sqlstate", None) or "-"
            raise DeliveryError(f"{type(exc).__name__} (sqlstate {state})") from exc

    def record_watermark(self, source: str, watermark: datetime) -> None:
        """Tell the consumer's schema how far the producer's delivery has progressed (monotone)."""
        schema = self._function.split(".", 1)[0]
        try:
            with self._db.system() as conn:
                conn.execute(
                    text(f"SELECT {schema}.record_watermark(:s, :w, :now)"),
                    {"s": source, "w": watermark, "now": self._clock.now()},
                )
        except DBAPIError as exc:
            state = getattr(exc.orig, "sqlstate", None) or "-"
            raise DeliveryError(f"{type(exc).__name__} (sqlstate {state})") from exc


class FileTransport:
    """LOCAL transport: appends each envelope as one JSON line (a stand-in consumer)."""

    name = "local-file"

    def __init__(self, path: Path) -> None:
        self._path = path

    def deliver(self, envelope: dict[str, Any]) -> str:
        try:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(envelope, separators=(",", ":"), sort_keys=True) + chr(10))
        except OSError as exc:
            raise DeliveryError(type(exc).__name__) from exc
        return "appended"
