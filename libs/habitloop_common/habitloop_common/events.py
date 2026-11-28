"""Event envelope contract and the publisher port (local in-memory adapter only in Phase 2).

The AWS EventBridge adapter and the transactional outbox relay are NOT implemented yet.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, Field


class EventEnvelope(BaseModel):
    """Common envelope for domain events (see docs/ - event design)."""

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    type: str
    version: str = "1"
    tenant_id: uuid.UUID
    correlation_id: str
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    data: dict[str, object] = Field(default_factory=dict)


class EventPublisher(Protocol):
    def publish(self, event: EventEnvelope) -> None: ...


class InMemoryEventPublisher:
    """Test/local adapter: keeps published events in a list."""

    def __init__(self) -> None:
        self.events: list[EventEnvelope] = []

    def publish(self, event: EventEnvelope) -> None:
        self.events.append(event)
