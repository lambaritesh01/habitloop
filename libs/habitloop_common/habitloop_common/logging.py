"""Structured JSON logging with a correlation id carried in a context variable."""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
_AUDIT = logging.getLogger("habitloop.audit")


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str, env: str) -> None:
        super().__init__()
        self._service = service
        self._env = env

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": self._service,
            "env": self._env,
            "correlation_id": correlation_id_var.get(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(service: str, env: str, level: str = "INFO") -> None:
    """Install the JSON handler. Only replaces handlers this function installed earlier, so
    handlers added by other code (e.g. pytest's caplog) are left untouched."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter(service, env))
    handler._habitloop = True  # type: ignore[attr-defined]
    root = logging.getLogger()
    root.handlers[:] = [h for h in root.handlers if not getattr(h, "_habitloop", False)]
    root.addHandler(handler)
    root.setLevel(level.upper())


def audit(event: str, **fields: object) -> None:
    """Audit event. Callers must never pass secrets (passwords, tokens, keys)."""
    _AUDIT.info(event, extra={"event": event, **fields})
