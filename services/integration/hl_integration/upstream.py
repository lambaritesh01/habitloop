"""Synchronous call the Integration Service makes ON BEHALF OF the caller when mapping a habit.

Activity ``GET /habits/{id}`` proves the habit exists, is the caller's (Activity answers 404 for
anyone else's habit, so another user's or tenant's habit can never be mapped) and is ACTIVE; its
unit and target are snapshotted so the normalisation step can validate quantities without calling
Activity again. The caller's token is forwarded only for this request and is never stored, logged or
placed in an event or in the asynchronous pipeline.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from urllib.parse import urlparse

import httpx
from habitloop_common.errors import ProblemError


@dataclass(frozen=True)
class HabitInfo:
    id: uuid.UUID
    unit: str
    target_value: Decimal
    status: str


class HabitLookup(Protocol):
    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        """None when the habit does not exist or is not the caller's."""


def _unavailable(reason: str) -> ProblemError:
    return ProblemError(
        503,
        "Service Unavailable",
        f"The Activity Service is unavailable ({reason})",
        code="UPSTREAM_UNAVAILABLE",
    )


def validate_base_url(url: str) -> str:
    parsed = urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.query
    ):
        raise ValueError("service URLs must be plain http(s) base URLs")
    return url.rstrip("/")


class HttpHabitLookup:
    def __init__(
        self,
        activity_url: str,
        *,
        timeout: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._activity = validate_base_url(activity_url)
        self._client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        try:
            r = self._client.get(
                f"{self._activity}/api/activity/v1/habits/{habit_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as exc:
            raise _unavailable(type(exc).__name__) from exc
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise _unavailable(f"activity returned {r.status_code}")
        body = r.json()
        return HabitInfo(
            id=uuid.UUID(body["id"]),
            unit=str(body["unit"]),
            target_value=Decimal(str(body["target_value"])),
            status=str(body["status"]),
        )

    def close(self) -> None:
        self._client.close()
