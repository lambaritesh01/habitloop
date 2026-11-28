"""Synchronous calls the Challenge Service makes ON BEHALF OF the caller (never in events).

* Activity ``GET /habits/{id}``: proves the habit exists, belongs to the caller (Activity answers
  404 for anyone else's habit) and is ACTIVE, and gives its schedule time zone. The Challenge
  Service never reads Activity tables.
* User ``GET /users/me``: the caller's display name, snapshotted as the public alias.

The caller's bearer token is forwarded only for these two requests: both services are intended
audiences (they share the ``habitloop-api`` audience and verify the token independently), each call
is the caller's own action, and the token is neither stored, logged nor placed in any event.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

import httpx
from habitloop_common.errors import ProblemError


@dataclass(frozen=True)
class HabitInfo:
    id: uuid.UUID
    timezone: str
    status: str


class Upstream(Protocol):
    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        """None when the habit does not exist or is not the caller's."""

    def alias(self, token: str) -> str: ...


def _unavailable(reason: str) -> ProblemError:
    return ProblemError(
        503,
        "Service Unavailable",
        f"A required service is unavailable ({reason})",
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


class HttpUpstream:
    def __init__(
        self,
        activity_url: str,
        user_url: str,
        *,
        timeout: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._activity = validate_base_url(activity_url)
        self._user = validate_base_url(user_url)
        self._client = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)

    def _get(self, url: str, token: str) -> httpx.Response:
        try:
            return self._client.get(url, headers={"Authorization": f"Bearer {token}"})
        except httpx.HTTPError as exc:
            raise _unavailable(type(exc).__name__) from exc

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        r = self._get(f"{self._activity}/api/activity/v1/habits/{habit_id}", token)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise _unavailable(f"activity returned {r.status_code}")
        body = r.json()
        return HabitInfo(
            id=uuid.UUID(body["id"]), timezone=body["schedule"]["timezone"], status=body["status"]
        )

    def alias(self, token: str) -> str:
        r = self._get(f"{self._user}/api/user/v1/users/me", token)
        if r.status_code != 200:
            raise _unavailable(f"user service returned {r.status_code}")
        return str(r.json()["display_name"])[:60]

    def close(self) -> None:
        self._client.close()
