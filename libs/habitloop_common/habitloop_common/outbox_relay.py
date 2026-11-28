"""Generic local outbox relay (ADR-006): one service schema's committed outbox -> a Transport.

One transaction per batch: ``<schema>.relay_claim`` locks rows (``FOR UPDATE SKIP LOCKED``), each
event is delivered, and only after the transport accepted it is the row acknowledged. A crash before
the commit rolls the acknowledgements back and the events are delivered again; consumers must be
idempotent. A failed delivery is recorded with ``relay_fail`` (bounded exponential backoff, dead
after ``max_attempts``) without blocking the rest.

After each run the relay may report a *delivery watermark* (``on_watermark``): the instant before
which every committed event of this schema has been handed to the transport (see
``relay_low_watermark``). Consumers use it to decide when a time window can be closed without
guessing a delivery delay.

``published_at`` + ``transport`` record "handed to the configured transport"; a local transport is
never an AWS publication. The relay needs no JWT and the outbox carries identifiers and state only.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text

from .clock import Clock
from .database import Database
from .eventbus import DeliveryError, Transport

log = logging.getLogger("habitloop.relay")
_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class RelayResult:
    delivered: int
    failed: int
    dead: int


@dataclass(frozen=True)
class RelayStatus:
    pending: int
    dead: int
    delivered: int
    oldest_pending_seconds: float | None


def to_envelope(row: Any) -> dict[str, Any]:
    """The published envelope: stable ``event_id``, original correlation id, contract payload."""
    return {
        "event_id": str(row["out_event_id"]),
        "type": row["out_event_type"],
        "version": row["out_schema_version"],
        "tenant_id": str(row["out_tenant_id"]),
        "correlation_id": row["out_correlation_id"],
        "occurred_at": row["out_occurred_at"].isoformat(),
        "data": row["out_payload"],
    }


class OutboxRelay:
    def __init__(
        self,
        db: Database,
        schema: str,
        transport: Transport,
        clock: Clock,
        *,
        batch: int = 20,
        max_attempts: int = 5,
        before_ack: Callable[[int], None] | None = None,
        on_watermark: Callable[[datetime], None] | None = None,
    ) -> None:
        if not _SCHEMA_RE.match(schema):
            raise ValueError("invalid schema name")
        self._db = db
        self._schema = schema
        self._transport = transport
        self._clock = clock
        self._batch = batch
        self._max_attempts = max_attempts
        self._before_ack = before_ack  # test hook: crash between delivery and acknowledgement
        self._on_watermark = on_watermark

    def run_once(self) -> RelayResult:
        delivered = failed = dead = 0
        s = self._schema
        with self._db.engine.connect() as conn, conn.begin():
            rows = (
                conn.execute(
                    text(f"SELECT * FROM {s}.relay_claim(:l, :now)"),  # noqa: S608
                    {"l": self._batch, "now": self._clock.now()},
                )
                .mappings()
                .all()
            )
            for row in rows:
                try:
                    self._transport.deliver(to_envelope(row))
                except DeliveryError as exc:
                    attempts = conn.execute(
                        text(f"SELECT {s}.relay_fail(:id, :err, :now, :max)"),
                        {
                            "id": row["out_id"],
                            "err": str(exc),
                            "now": self._clock.now(),
                            "max": self._max_attempts,
                        },
                    ).scalar_one()
                    failed += 1
                    dead += 1 if attempts >= self._max_attempts else 0
                    log.warning(
                        "delivery failed",
                        extra={"outbox_id": row["out_id"], "attempts": attempts, "error": str(exc)},
                    )
                    continue
                if self._before_ack is not None:
                    self._before_ack(row["out_id"])
                conn.execute(
                    text(f"SELECT {s}.relay_ack(:id, :t, :now)"),
                    {"id": row["out_id"], "t": self._transport.name, "now": self._clock.now()},
                )
                delivered += 1
        self._report_watermark()
        return RelayResult(delivered, failed, dead)

    def _report_watermark(self) -> None:
        if self._on_watermark is None:
            return
        with (
            self._db.system() as conn
        ):  # the FLOOR: a fresh transaction id, committed before the snapshot below
            floor = conn.execute(text("SELECT pg_current_xact_id()::text")).scalar_one()
        with self._db.system() as conn:
            w = conn.execute(
                text(f"SELECT {self._schema}.relay_low_watermark(:now, :floor)"),
                {"now": self._clock.now(), "floor": floor},
            ).scalar_one()
        if w is not None:
            self._on_watermark(w)

    def drain(self, max_rounds: int = 50) -> RelayResult:
        total = RelayResult(0, 0, 0)
        for _ in range(max_rounds):
            r = self.run_once()
            total = RelayResult(
                total.delivered + r.delivered, total.failed + r.failed, total.dead + r.dead
            )
            if r.delivered == 0 and r.failed == 0:
                break
        return total

    def status(self) -> RelayStatus:
        with self._db.system() as conn:
            r = conn.execute(
                text(f"SELECT * FROM {self._schema}.relay_status(:now)"),  # noqa: S608
                {"now": self._clock.now()},
            ).one()
        return RelayStatus(r[0], r[1], r[2], float(r[3]) if r[3] is not None else None)
