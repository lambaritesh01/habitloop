"""``HttpUpstream``: header contract, status mapping, token handling. No database, no real network (httpx mock transport)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from habitloop_common.errors import ProblemError
from hl_recommendation.upstream import HttpUpstream, ScheduleRejected, validate_base_url

CALLER_BEARER = "eyJ.header.payload-secret-token"
HABIT = uuid.uuid4()
VERSION = {"id": str(uuid.uuid4()), "version_number": 2, "effective_from": "2026-12-30"}
SCHEDULE = {
    "id": str(uuid.uuid4()),
    "version_number": 1,
    "frequency": "DAILY",
    "weekdays": [1, 2, 3, 4, 5, 6, 7],
    "window_start": "07:00:00",
    "window_end": "21:00:00",
    "timezone": "Europe/Berlin",
}


def upstream(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[HttpUpstream, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return (
        HttpUpstream(
            "http://activity.test", "http://analytics.test", transport=httpx.MockTransport(wrapped)
        ),
        seen,
    )


def test_apply_sends_the_precondition_the_idempotency_key_and_the_source() -> None:
    up, seen = upstream(
        lambda r: httpx.Response(200, json=VERSION, headers={"Idempotent-Replay": "true"})
    )
    op = uuid.uuid4()
    applied = up.apply_schedule(CALLER_BEARER, HABIT, {"frequency": "DAILY"}, 3, op)
    request = seen[0]
    assert (
        request.method == "PATCH"
        and request.url.path == f"/api/activity/v1/habits/{HABIT}/schedule"
    )
    assert request.headers["Expected-Schedule-Version"] == "3"
    assert request.headers["Idempotency-Key"] == str(op)
    assert request.headers["X-Schedule-Source"] == "RECOMMENDATION"
    assert request.headers["Authorization"] == f"Bearer {CALLER_BEARER}"
    assert json.loads(request.content) == {"frequency": "DAILY"}
    assert applied.version_number == 2 and applied.replayed is True
    assert str(applied.effective_from) == "2026-12-30"


def test_a_first_application_is_not_marked_as_a_replay() -> None:
    up, _ = upstream(lambda r: httpx.Response(200, json=VERSION))
    assert up.apply_schedule(CALLER_BEARER, HABIT, {}, 1, uuid.uuid4()).replayed is False


@pytest.mark.parametrize(
    "code",
    ["SCHEDULE_VERSION_CONFLICT", "SCHEDULE_UNCHANGED", "HABIT_ARCHIVED", "EFFECTIVE_DATE_INVALID"],
)
def test_activity_conflicts_become_stale_rejections(code: str) -> None:
    up, _ = upstream(lambda r: httpx.Response(409, json={"code": code}))
    with pytest.raises(ScheduleRejected) as exc:
        up.apply_schedule(CALLER_BEARER, HABIT, {}, 1, uuid.uuid4())
    assert exc.value.code == code


def test_not_found_and_invalid_proposals_are_rejections_too() -> None:
    for status, expected in ((404, "NOT_FOUND"), (422, "REJECTED")):
        up, _ = upstream(lambda r, s=status: httpx.Response(s, text="not json"))
        with pytest.raises(ScheduleRejected) as exc:
            up.apply_schedule(CALLER_BEARER, HABIT, {}, 1, uuid.uuid4())
        assert exc.value.code == expected


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_errors_are_an_outage_never_a_stale_verdict(status: int) -> None:
    up, _ = upstream(lambda r: httpx.Response(status))
    with pytest.raises(ProblemError) as exc:
        up.apply_schedule(CALLER_BEARER, HABIT, {}, 1, uuid.uuid4())
    assert exc.value.status == 503 and exc.value.code == "UPSTREAM_UNAVAILABLE"


@pytest.mark.parametrize(
    "error", [httpx.ConnectError("x"), httpx.ReadTimeout("x"), httpx.RemoteProtocolError("x")]
)
def test_transport_failures_are_an_outage_and_never_leak_the_token(error: Exception) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise error

    up, _ = upstream(boom)
    with pytest.raises(ProblemError) as exc:
        up.apply_schedule(CALLER_BEARER, HABIT, {}, 1, uuid.uuid4())
    assert exc.value.status == 503
    assert CALLER_BEARER not in str(exc.value.detail) and CALLER_BEARER not in repr(exc.value)


def test_a_refused_token_is_surfaced_as_an_authentication_problem() -> None:
    for status in (401, 403):
        up, _ = upstream(lambda r, s=status: httpx.Response(s))
        with pytest.raises(ProblemError) as exc:
            up.habit(CALLER_BEARER, HABIT)
        assert exc.value.status == status


def test_habit_maps_the_schedule_in_force_and_the_pending_change() -> None:
    pending = {
        **SCHEDULE,
        "id": str(uuid.uuid4()),
        "version_number": 2,
        "window_start": "08:00:00",
    }
    body: dict[str, Any] = {
        "id": str(HABIT),
        "status": "ACTIVE",
        "schedule": SCHEDULE,
        "pending_schedule": pending,
    }
    up, seen = upstream(lambda r: httpx.Response(200, json=body))
    state = up.habit(CALLER_BEARER, HABIT)
    assert state is not None and state.schedule.version_number == 1
    assert state.pending is not None and state.pending.version_number == 2
    assert state.schedule.weekdays == (1, 2, 3, 4, 5, 6, 7)
    assert seen[0].headers["Authorization"] == f"Bearer {CALLER_BEARER}"
    assert upstream(lambda r: httpx.Response(404))[0].habit(CALLER_BEARER, HABIT) is None


def test_analytics_reads_only_the_recommendation_input() -> None:
    up, seen = upstream(lambda r: httpx.Response(200, json={"habit_id": str(HABIT)}))
    assert up.analytics(CALLER_BEARER, HABIT) == {"habit_id": str(HABIT)}
    assert seen[0].url.host == "analytics.test"
    assert seen[0].url.path == f"/api/analytics/v1/habits/{HABIT}/recommendation-input"
    assert upstream(lambda r: httpx.Response(404))[0].analytics(CALLER_BEARER, HABIT) is None


def test_redirects_are_not_followed_so_the_token_cannot_be_forwarded_elsewhere() -> None:
    up, seen = upstream(lambda r: httpx.Response(302, headers={"Location": "http://evil.test/"}))
    with pytest.raises(ProblemError):
        up.habit(CALLER_BEARER, HABIT)
    assert len(seen) == 1


@pytest.mark.parametrize("bad", ["ftp://a", "http://u:p@host", "http://host?x=1", "nonsense", ""])
def test_service_urls_must_be_plain_http_bases(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_base_url(bad)
    assert validate_base_url("http://127.0.0.1:8002/") == "http://127.0.0.1:8002"
