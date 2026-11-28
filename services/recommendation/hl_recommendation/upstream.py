"""Synchronous calls the Recommendation Service makes ON BEHALF OF the caller (never in events).

* Activity ``GET /habits/{id}``: the AUTHORITATIVE schedule (in force and any pending change).
* Activity ``PATCH /habits/{id}/schedule``: the only way a schedule changes. Sent with an
  ``Expected-Schedule-Version`` precondition and an ``Idempotency-Key`` equal to the
  recommendation id, both enforced atomically by Activity, so a concurrent manual edit or a
  retry can neither be overwritten nor create a second version.
* Analytics ``GET /habits/{id}/recommendation-input``: the only historical-statistics read.

The caller's bearer token is forwarded only for these requests (all three services share the
``habitloop-api`` audience and verify it independently); it is never stored, logged or placed
in a record or event.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, time
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx
from habitloop_common.errors import ProblemError
from habitloop_common.logging import correlation_id_var

from .rules import ScheduleView


@dataclass(frozen=True)
class HabitState:
    id: uuid.UUID
    status: str  # ACTIVE | ARCHIVED
    schedule: ScheduleView  # the version in force now
    pending: ScheduleView | None  # a change that takes effect at the next local midnight


@dataclass(frozen=True)
class Applied:
    version_id: uuid.UUID
    version_number: int
    effective_from: date
    replayed: bool


class ScheduleRejected(Exception):
    """Activity refused the change for a reason that makes the proposal stale (not an outage)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Upstream(Protocol):
    def habit(self, token: str, habit_id: uuid.UUID) -> HabitState | None:
        """None when the habit does not exist or is not the caller's."""

    def analytics(self, token: str, habit_id: uuid.UUID) -> dict[str, Any] | None:
        """The recommendation-input document, or None when Analytics does not know the habit."""

    def apply_schedule(
        self,
        token: str,
        habit_id: uuid.UUID,
        proposed: dict[str, Any],
        expected_version: int,
        operation_id: uuid.UUID,
    ) -> Applied: ...


def unavailable(reason: str) -> ProblemError:
    return ProblemError(
        503,
        "Service Unavailable",
        f"A required service is unavailable ({reason}); retry the same request",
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


def _schedule(body: dict[str, Any]) -> ScheduleView:
    return ScheduleView(
        schedule_version_id=str(body["id"]),
        version_number=int(body["version_number"]),
        frequency=body["frequency"],
        weekdays=tuple(sorted(int(d) for d in body["weekdays"])),
        window_start=time.fromisoformat(body["window_start"]),
        window_end=time.fromisoformat(body["window_end"]),
        timezone=body["timezone"],
    )


class HttpUpstream:
    def __init__(
        self,
        activity_url: str,
        analytics_url: str,
        *,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._activity = validate_base_url(activity_url)
        self._analytics = validate_base_url(analytics_url)
        self._client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)

    @staticmethod
    def _headers(token: str, extra: dict[str, str] | None = None) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "X-Correlation-ID": correlation_id_var.get(),
            **(extra or {}),
        }

    def _send(
        self, method: str, url: str, headers: dict[str, str], **kwargs: Any
    ) -> httpx.Response:
        try:
            return self._client.request(method, url, headers=headers, **kwargs)
        except (
            httpx.HTTPError
        ) as exc:  # timeouts and connection failures: the outcome may be unknown
            raise unavailable(type(exc).__name__) from exc

    @staticmethod
    def _check_auth(r: httpx.Response) -> None:
        if r.status_code in (401, 403):
            raise ProblemError(
                r.status_code,
                "Not authorised",
                "The access token was refused",
                code="UPSTREAM_AUTH",
            )

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitState | None:
        r = self._send(
            "GET", f"{self._activity}/api/activity/v1/habits/{habit_id}", self._headers(token)
        )
        self._check_auth(r)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise unavailable(f"activity returned {r.status_code}")
        body = r.json()
        if body.get("schedule") is None:
            raise unavailable("activity returned no schedule")
        return HabitState(
            id=uuid.UUID(body["id"]),
            status=body["status"],
            schedule=_schedule(body["schedule"]),
            pending=_schedule(body["pending_schedule"]) if body.get("pending_schedule") else None,
        )

    def analytics(self, token: str, habit_id: uuid.UUID) -> dict[str, Any] | None:
        r = self._send(
            "GET",
            f"{self._analytics}/api/analytics/v1/habits/{habit_id}/recommendation-input",
            self._headers(token),
        )
        self._check_auth(r)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise unavailable(f"analytics returned {r.status_code}")
        document: dict[str, Any] = r.json()
        return document

    def apply_schedule(
        self,
        token: str,
        habit_id: uuid.UUID,
        proposed: dict[str, Any],
        expected_version: int,
        operation_id: uuid.UUID,
    ) -> Applied:
        r = self._send(
            "PATCH",
            f"{self._activity}/api/activity/v1/habits/{habit_id}/schedule",
            self._headers(
                token,
                {
                    "Expected-Schedule-Version": str(expected_version),
                    "Idempotency-Key": str(operation_id),
                    "X-Schedule-Source": "RECOMMENDATION",
                },
            ),
            json=proposed,
        )
        self._check_auth(r)
        if r.status_code == 200:
            body = r.json()
            return Applied(
                version_id=uuid.UUID(body["id"]),
                version_number=int(body["version_number"]),
                effective_from=date.fromisoformat(body["effective_from"]),
                replayed=r.headers.get("Idempotent-Replay") == "true",
            )
        if r.status_code in (404, 409, 422):
            try:
                code = str(r.json().get("code") or "REJECTED")
            except ValueError:
                code = "REJECTED"
            raise ScheduleRejected(code if r.status_code != 404 else "NOT_FOUND")
        raise unavailable(f"activity returned {r.status_code}")

    def close(self) -> None:
        self._client.close()
