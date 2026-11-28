"""Phase 3F extension: atomic ``Expected-Schedule-Version`` precondition and ``Idempotency-Key`` on the schedule change.

The checks run inside the database function under the habit row lock, so a concurrent edit cannot slip between a caller's
read and its write, and a retry can never create a second version.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = pytest.mark.integration
BASE = "/api/activity/v1"


def patch(api, client, who, habit_id, headers=None, **over):
    return client.patch(
        f"{BASE}/habits/{habit_id}/schedule",
        json=api.schedule(**over),
        headers={**who.auth, **(headers or {})},
    )


def versions(client, who, habit_id):
    return client.get(f"{BASE}/habits/{habit_id}/schedule-versions", headers=who.auth).json()


def test_defaults_are_unchanged_and_report_the_source(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    r = patch(api, client, me, h, window_start="08:00")
    assert (
        r.status_code == 200
        and r.json()["created_by_source"] == "USER"
        and "idempotent-replay" not in r.headers
    )


def test_expected_version_matches_and_the_source_is_recorded(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    r = patch(
        api,
        client,
        me,
        h,
        headers={"Expected-Schedule-Version": "1", "X-Schedule-Source": "RECOMMENDATION"},
        window_start="08:00",
    )
    assert (
        r.status_code == 200
        and r.json()["created_by_source"] == "RECOMMENDATION"
        and r.json()["version_number"] == 2
    )


def test_a_stale_expected_version_is_rejected_atomically(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    assert (
        patch(api, client, me, h, window_start="08:00").status_code == 200
    )  # a newer (pending) manual version 2
    r = patch(api, client, me, h, headers={"Expected-Schedule-Version": "1"}, window_start="09:00")
    assert r.status_code == 409 and r.json()["code"] == "SCHEDULE_VERSION_CONFLICT"
    assert [v["version_number"] for v in versions(client, me, h)] == [
        1,
        2,
    ]  # nothing was created, nothing superseded
    assert not any(v["superseded"] for v in versions(client, me, h))
    ok = patch(api, client, me, h, headers={"Expected-Schedule-Version": "2"}, window_start="09:00")
    assert (
        ok.status_code == 200 and ok.json()["version_number"] == 3
    )  # pending versions count as the latest version


def test_a_replay_returns_the_same_version_and_creates_nothing(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    key = str(uuid.uuid4())
    first = patch(
        api,
        client,
        me,
        h,
        headers={"Idempotency-Key": key, "Expected-Schedule-Version": "1"},
        window_start="08:00",
    )
    again = patch(
        api,
        client,
        me,
        h,
        headers={"Idempotency-Key": key, "Expected-Schedule-Version": "1"},
        window_start="08:00",
    )
    assert (
        first.status_code == again.status_code == 200
        and again.headers["idempotent-replay"] == "true"
    )
    assert again.json()["id"] == first.json()["id"] and len(versions(client, me, h)) == 2


def test_a_replay_still_succeeds_after_later_edits_and_even_after_archiving(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    key = str(uuid.uuid4())
    first = patch(api, client, me, h, headers={"Idempotency-Key": key}, window_start="08:00")
    assert (
        patch(api, client, me, h, window_start="10:00").status_code == 200
    )  # a later manual edit supersedes the pending one
    again = patch(
        api,
        client,
        me,
        h,
        headers={"Idempotency-Key": key, "Expected-Schedule-Version": "1"},
        window_start="08:00",
    )
    assert (
        again.status_code == 200 and again.json()["id"] == first.json()["id"]
    )  # the precondition is not re-evaluated on a replay
    assert client.post(f"{BASE}/habits/{h}/archive", headers=me.auth).status_code == 200
    assert (
        patch(
            api, client, me, h, headers={"Idempotency-Key": key}, window_start="08:00"
        ).status_code
        == 200
    )


def test_reusing_the_key_for_a_different_schedule_is_a_conflict(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    key = str(uuid.uuid4())
    assert (
        patch(
            api, client, me, h, headers={"Idempotency-Key": key}, window_start="08:00"
        ).status_code
        == 200
    )
    r = patch(api, client, me, h, headers={"Idempotency-Key": key}, window_start="09:00")
    assert (
        r.status_code == 409
        and r.json()["code"] == "OPERATION_ID_REUSED"
        and len(versions(client, me, h)) == 2
    )


def test_the_key_is_scoped_to_the_habit_and_the_owner(api, client):
    me, other = api.person(), api.person()
    h1, h2 = api.create_habit(me)["id"], api.create_habit(me)["id"]
    key = str(uuid.uuid4())
    a = patch(api, client, me, h1, headers={"Idempotency-Key": key}, window_start="08:00")
    b = patch(api, client, me, h2, headers={"Idempotency-Key": key}, window_start="08:00")
    assert a.status_code == b.status_code == 200 and a.json()["id"] != b.json()["id"]
    assert (
        patch(
            api, client, other, h1, headers={"Idempotency-Key": key}, window_start="08:00"
        ).status_code
        == 404
    )


def test_concurrent_requests_with_one_key_create_a_single_version(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    key = str(uuid.uuid4())
    with ThreadPoolExecutor(6) as pool:
        out = list(
            pool.map(
                lambda _: patch(
                    api,
                    client,
                    me,
                    h,
                    headers={"Idempotency-Key": key, "Expected-Schedule-Version": "1"},
                    window_start="08:00",
                ),
                range(6),
            )
        )
    assert [r.status_code for r in out] == [200] * 6 and len({r.json()["id"] for r in out}) == 1
    assert len(versions(client, me, h)) == 2


def test_concurrent_conditional_edits_have_exactly_one_winner(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    starts = ["08:00", "09:00", "10:00", "11:00"]
    with ThreadPoolExecutor(4) as pool:
        out = list(
            pool.map(
                lambda s: patch(
                    api, client, me, h, headers={"Expected-Schedule-Version": "1"}, window_start=s
                ),
                starts,
            )
        )
    codes = sorted(r.status_code for r in out)
    assert codes == [200, 409, 409, 409] and len(versions(client, me, h)) == 2
    assert {r.json()["code"] for r in out if r.status_code == 409} == {"SCHEDULE_VERSION_CONFLICT"}


def test_invalid_headers_are_rejected_before_any_change(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    for headers in (
        {"Expected-Schedule-Version": "0"},
        {"Expected-Schedule-Version": "x"},
        {"Idempotency-Key": "not-a-uuid"},
        {"X-Schedule-Source": "ADMIN"},
    ):
        assert patch(api, client, me, h, headers=headers, window_start="08:00").status_code == 422
    assert len(versions(client, me, h)) == 1


def test_the_unchanged_schedule_check_still_applies(api, client):
    me = api.person()
    h = api.create_habit(me)["id"]
    r = patch(
        api,
        client,
        me,
        h,
        headers={"Expected-Schedule-Version": "1", "Idempotency-Key": str(uuid.uuid4())},
    )
    assert r.status_code == 409 and r.json()["code"] == "SCHEDULE_UNCHANGED"
