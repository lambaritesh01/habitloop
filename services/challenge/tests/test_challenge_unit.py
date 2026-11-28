"""Unit tests that need no database: request models, upstream client, consumer contract."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest
from habitloop_common.errors import ProblemError
from habitloop_common.testing import make_event
from hl_challenge.schemas import ChallengeCreate, ChallengePatch, JoinRequest
from hl_challenge.upstream import HttpUpstream, validate_base_url
from hl_challenge.worker import PERMANENT, Envelope
from pydantic import ValidationError

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts" / "events"
BODY = {
    "name": "Valid name",
    "visibility": "PUBLIC",
    "target_value": 3,
    "starts_on": "2026-12-05",
    "ends_on": "2026-12-15",
}


# ---- request models ------------------------------------------------------------------------------------------
def test_a_valid_challenge_is_accepted_and_dates_are_inclusive():
    assert ChallengeCreate(**BODY).starts_on.isoformat() == "2026-12-05"
    assert (
        ChallengeCreate(**{**BODY, "ends_on": "2026-12-05"}).ends_on.isoformat() == "2026-12-05"
    )  # one-day challenge


@pytest.mark.parametrize(
    "override",
    [
        {"ends_on": "2026-12-04"},
        {"ends_on": "2027-12-07"},
        {"target_value": 0},
        {"name": " a "},
        {"visibility": "public"},
        {"extra": 1},
    ],
)
def test_invalid_challenges_raise(override):
    with pytest.raises(ValidationError):
        ChallengeCreate(**{**BODY, **override})


def test_patch_requires_a_field_and_forbids_null_rules():
    with pytest.raises(ValidationError):
        ChallengePatch()
    with pytest.raises(ValidationError):
        ChallengePatch(target_value=None)
    assert ChallengePatch(description=None).model_fields_set == {
        "description"
    }  # explicit null clears the text
    assert ChallengePatch(community_id=None).model_fields_set == {"community_id"}


def test_join_requests_carry_only_a_habit_id():
    with pytest.raises(ValidationError):
        JoinRequest(habit_id=uuid.uuid4(), user_id=uuid.uuid4())
    with pytest.raises(ValidationError):
        JoinRequest(habit_id="nope")


# ---- upstream client -------------------------------------------------------------------------------------------
HABIT = {"id": str(uuid.uuid4()), "status": "ACTIVE", "schedule": {"timezone": "Asia/Tokyo"}}


def upstream(handler):
    return HttpUpstream(
        "http://activity.test", "http://user.test", transport=httpx.MockTransport(handler)
    )


def test_the_callers_token_goes_only_to_the_configured_services_as_a_bearer_header():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.url.host,
                request.url.path,
                request.headers["authorization"],
                request.url.query,
            )
        )
        if request.url.host == "activity.test":
            return httpx.Response(200, json=HABIT)
        return httpx.Response(200, json={"display_name": "Ada Lovelace"})

    up = upstream(handler)
    info = up.habit("tok123", uuid.UUID(HABIT["id"]))
    assert (info.timezone, info.status) == ("Asia/Tokyo", "ACTIVE") and up.alias(
        "tok123"
    ) == "Ada Lovelace"
    assert seen == [
        ("activity.test", f"/api/activity/v1/habits/{HABIT['id']}", "Bearer tok123", b""),
        ("user.test", "/api/user/v1/users/me", "Bearer tok123", b""),
    ]


def test_not_found_means_not_the_callers_habit():
    assert upstream(lambda r: httpx.Response(404)).habit("t", uuid.uuid4()) is None


@pytest.mark.parametrize("status", [401, 403, 500, 502])
def test_unexpected_upstream_statuses_fail_closed(status):
    with pytest.raises(ProblemError) as caught:
        upstream(lambda r: httpx.Response(status)).habit("t", uuid.uuid4())
    assert caught.value.status == 503 and caught.value.code == "UPSTREAM_UNAVAILABLE"
    with pytest.raises(ProblemError):
        upstream(lambda r: httpx.Response(status)).alias("t")


def test_network_errors_fail_closed_without_leaking_the_token():
    def boom(request):
        raise httpx.ConnectTimeout("timed out")

    with pytest.raises(ProblemError) as caught:
        upstream(boom).alias("secret-token")
    assert "secret-token" not in str(caught.value.detail) and caught.value.status == 503


def test_redirects_are_not_followed():
    up = upstream(lambda r: httpx.Response(302, headers={"location": "http://evil.test/"}))
    with pytest.raises(ProblemError):
        up.habit("t", uuid.uuid4())


@pytest.mark.parametrize(
    "url", ["ftp://x.test", "http://user:pw@x.test", "http://x.test/?a=1", "x.test", ""]
)
def test_service_urls_must_be_plain_http_base_urls(url):
    with pytest.raises(ValueError):
        validate_base_url(url)


# ---- consumer contract -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kind", ["completed", "missed", "corrected"])
def test_the_synthetic_events_follow_the_committed_contract_and_the_consumer_accepts_them(kind):
    jsonschema = pytest.importorskip("jsonschema")
    event = make_event(
        str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()), kind=kind, version=3
    )
    schema = json.loads(
        (CONTRACTS / f"activity.occurrence.{kind}.v1.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(event, schema)
    assert Envelope.model_validate(event).data.state_version == 3


def test_the_consumer_rejects_what_the_contract_does_not_allow():
    base = make_event(str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4()))
    for broken in (
        {**base, "version": 2},
        {**base, "type": "activity.habit.created"},
        {**base, "data": {**base["data"], "status": "OPEN"}},
        {**base, "data": {k: v for k, v in base["data"].items() if k != "occurrence_id"}},
        {**base, "tenant_id": "nope"},
    ):
        with pytest.raises(ValidationError):
            Envelope.model_validate(broken)


def test_permanent_failures_are_the_contract_errors_only():
    assert {"HL330", "HL331", "HL332", "HL333", "HL334"} == PERMANENT
