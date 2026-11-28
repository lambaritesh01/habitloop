"""Integration event contract (schema version 1).

``integration.event.received`` is written to ``integration.outbox`` in the SAME transaction as the
raw event and tells the normalisation Lambda WHICH trusted raw record to process. It deliberately
carries identifiers only: the raw payload, the connection mapping and the trusted ingestion time are
re-read from the database by the handler, so a forged or tampered envelope cannot change tenant,
user, habit or timing.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from habitloop_common.event_contracts import build_json_schemas
from pydantic import BaseModel, ConfigDict


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EventReceivedData(_Data):
    raw_event_id: uuid.UUID
    connection_id: uuid.UUID
    user_id: uuid.UUID
    habit_id: uuid.UUID
    partner_code: str
    ingested_at: datetime


EVENT_TYPES: dict[str, type[_Data]] = {"integration.event.received": EventReceivedData}
SCHEMA_VERSION = 1


def json_schemas() -> dict[str, dict[str, Any]]:
    return build_json_schemas(dict(EVENT_TYPES), SCHEMA_VERSION)
