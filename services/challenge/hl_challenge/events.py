"""Challenge lifecycle event contracts (schema version 1) for downstream consumers (Phase 3E).

Written to ``challenge.outbox`` by triggers inside the same transaction as the state change
(migration 0003) and published by the local relay (``hl_challenge.relay``). Payloads carry opaque
identifiers and state only: no display alias, e-mail address, token or free text. ``entity_version``
increases on every update of the challenge or participation row, so consumers apply events
last-writer-wins per entity. Delivery is at least once and unordered.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from habitloop_common.event_contracts import build_json_schemas
from pydantic import BaseModel, ConfigDict


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChallengeCreatedData(_Data):
    challenge_id: uuid.UUID
    owner_tenant_id: uuid.UUID
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_value: int
    starts_on: date
    ends_on: date
    community_id: uuid.UUID | None
    entity_version: int


class ChallengeCancelledData(_Data):
    challenge_id: uuid.UUID
    owner_tenant_id: uuid.UUID
    cancelled_at: datetime
    entity_version: int


class ParticipationData(_Data):
    participation_id: uuid.UUID
    challenge_id: uuid.UUID
    owner_tenant_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    habit_id: uuid.UUID
    visibility: Literal["PUBLIC", "PRIVATE"]
    target_value: int
    status: Literal["ACTIVE", "COMPLETED", "LEFT"]
    progress: int
    joined_at: datetime
    completed_at: datetime | None
    finalized_at: datetime | None
    reconciled: bool
    entity_version: int


EVENT_TYPES: dict[str, type[_Data]] = {
    "challenge.challenge.created": ChallengeCreatedData,
    "challenge.challenge.cancelled": ChallengeCancelledData,
    "challenge.participation.joined": ParticipationData,
    "challenge.participation.left": ParticipationData,
    "challenge.participation.progressed": ParticipationData,
    "challenge.participation.completed": ParticipationData,
    "challenge.participation.finalised": ParticipationData,
}
SCHEMA_VERSION = 1


def json_schemas() -> dict[str, dict[str, Any]]:
    return build_json_schemas(dict(EVENT_TYPES), SCHEMA_VERSION)
