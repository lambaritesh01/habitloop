"""Integration Service API models. Requests reject unknown fields and never accept identity."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr

Status = Literal["RECEIVED", "PROCESSED", "REJECTED", "RETRY", "DEAD"]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PartnerOut(BaseModel):
    code: str = Field(examples=["habitloop-connect"])
    display_name: str = Field(examples=["HabitLoop Connect"])
    description: str
    signature_scheme: str = Field(examples=["hmac-sha256-v1"])
    max_payload_bytes: int


class ConnectionCreate(_Request):
    partner_code: str = Field(pattern=r"^[a-z][a-z0-9-]{2,40}$", examples=["habitloop-connect"])


class HabitMap(_Request):
    habit_id: uuid.UUID


class ConnectionOut(BaseModel):
    id: uuid.UUID
    partner_code: str
    status: Literal["ACTIVE", "REVOKED"]
    habit_id: uuid.UUID | None
    habit_unit: str | None
    habit_target: Decimal | None
    created_at: datetime
    mapped_at: datetime | None
    revoked_at: datetime | None


class ConnectionCreated(ConnectionOut):
    key_id: uuid.UUID = Field(description="Send as X-HL-Key-Id")
    signing_secret: str = Field(
        description="Shown ONCE. Used by the partner to sign requests; never returned again."
    )


class EventOut(BaseModel):
    id: uuid.UUID
    connection_id: uuid.UUID
    habit_id: uuid.UUID
    external_event_id: str
    status: Status
    outcome_code: str | None
    attempts: int
    ingested_at: datetime
    processed_at: datetime | None
    activity_status: Literal["OPEN", "DONE", "MISSED"] | None


class IngestAccepted(BaseModel):
    raw_event_id: uuid.UUID
    status: Status
    duplicate: bool


class PartnerEvent(BaseModel):
    """The HabitLoop Connect payload as the NORMALISATION step interprets it.

    The ingestion endpoint stores the authenticated body as received, so an invalid business
    payload leaves evidence instead of being dropped.
    """

    model_config = ConfigDict(extra="forbid")
    event_id: StrictStr = Field(pattern=r"^[A-Za-z0-9._:-]{6,64}$")
    event_type: Literal["activity.recorded"]
    value: Decimal = Field(gt=0, le=1_000_000, max_digits=12, decimal_places=3)
    unit: StrictStr = Field(min_length=1, max_length=32)
    occurred_at: datetime
