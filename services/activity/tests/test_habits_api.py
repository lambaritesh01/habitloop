"""Habit management and ownership through the real API and a real PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

pytestmark = pytest.mark.integration
BASE = "/api/activity/v1"


def test_daily_habit_is_created_with_fourteen_open_occurrences(api, client):
    me = api.person()
    habit = api.create_habit(me, name="Meditate", unit="min", target_value="10")
    assert habit["status"] == "ACTIVE" and habit["target_value"] == "10.000"
    assert habit["schedule"]["frequency"] == "DAILY"
    assert habit["schedule"]["weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert habit["schedule"]["effective_from"] == "2026-12-05" and habit["pending_schedule"] is None
    occurrences = api.occurrences(me, habit["id"], "2026-12-05", "2026-12-31")
    assert len(occurrences) == 14
    assert {o["status"] for o in occurrences} == {"OPEN"}
    assert {o["target_value"] for o in occurrences} == {"10.000"}
    assert {o["schedule_version_id"] for o in occurrences} == {habit["schedule"]["id"]}


def test_weekday_habit_only_has_occurrences_on_its_weekdays(api):
    me = api.person()
    habit = api.create_habit(
        me, schedule=api.schedule(frequency="WEEKLY_DAYS", weekdays=[1, 3, 5])
    )  # created on Saturday 5 Dec
    dates = [o["local_date"] for o in api.occurrences(me, habit["id"], "2026-12-05", "2026-12-31")]
    assert dates == [
        "2026-12-07",
        "2026-12-09",
        "2026-12-11",
        "2026-12-14",
        "2026-12-16",
        "2026-12-18",
    ]


def test_seven_distinct_weekdays_are_normalised_to_daily(api):
    habit = api.create_habit(
        api.person(), schedule=api.schedule(frequency="WEEKLY_DAYS", weekdays=[3, 2, 1, 7, 6, 5, 4])
    )
    assert habit["schedule"]["frequency"] == "DAILY"


@pytest.mark.parametrize(
    "override",
    [
        {"target_value": "0"},
        {"target_value": "-2"},
        {"target_value": "1000001"},
        {"target_value": "1.2345"},
        {"name": ""},
        {"name": "x" * 81},
        {"unit": "u" * 21},
        {"integration_metric": "heart_rate"},
        {"user_id": str(uuid.uuid4())},
        {"tenant_id": str(uuid.uuid4())},
        {"schedule": {"frequency": "WEEKLY_DAYS", "weekdays": [1, 1], "timezone": "Europe/Berlin"}},
        {"schedule": {"frequency": "WEEKLY_DAYS", "weekdays": [], "timezone": "Europe/Berlin"}},
        {"schedule": {"frequency": "DAILY", "weekdays": [1, 2], "timezone": "Europe/Berlin"}},
        {"schedule": {"frequency": "DAILY", "timezone": "Mars/Olympus"}},
        {
            "schedule": {
                "frequency": "DAILY",
                "timezone": "Europe/Berlin",
                "window_start": "21:00",
                "window_end": "07:00",
            }
        },
        {
            "schedule": {
                "frequency": "DAILY",
                "timezone": "Europe/Berlin",
                "window_start": "22:00",
                "window_end": "01:00",
            }
        },
    ],
)
def test_invalid_habits_are_rejected_without_side_effects(api, client, override):
    me = api.person()
    body = {"name": "Valid", "schedule": api.schedule(), **override}
    r = client.post(f"{BASE}/habits", json=body, headers=me.auth)
    assert r.status_code == 422 and r.json()["errors"]
    assert client.get(f"{BASE}/habits?status=ALL", headers=me.auth).json() == []


def test_listing_and_retrieval_return_only_the_callers_own_habits(api, client):
    me, colleague = api.person(), None
    colleague = api.person(me.tenant_id)
    mine = [api.create_habit(me, name=f"mine {i}") for i in range(2)]
    theirs = api.create_habit(colleague, name="theirs")
    listing = client.get(f"{BASE}/habits", headers=me.auth).json()
    assert {h["id"] for h in listing} == {h["id"] for h in mine}  # same instant: order is by id
    assert theirs["id"] not in str(listing)
    assert (
        client.get(f"{BASE}/habits/{mine[0]['id']}", headers=me.auth).json()["name"]
        == mine[0]["name"]
    )


def test_same_tenant_colleagues_cannot_touch_each_others_habits(api, client):
    owner = api.person(role="TENANT_ADMIN")
    colleague = api.person(owner.tenant_id)
    admin = api.person(owner.tenant_id, role="TENANT_ADMIN")  # administrators get no special access
    habit = api.create_habit(owner)
    occ = api.occurrences(owner, habit["id"])[0]
    h = habit["id"]
    for who in (colleague, admin):
        assert client.get(f"{BASE}/habits/{h}", headers=who.auth).status_code == 404
        assert (
            client.patch(f"{BASE}/habits/{h}", json={"name": "x"}, headers=who.auth).status_code
            == 404
        )
        assert client.post(f"{BASE}/habits/{h}/archive", headers=who.auth).status_code == 404
        assert (
            client.patch(
                f"{BASE}/habits/{h}/schedule",
                json=api.schedule(frequency="WEEKLY_DAYS", weekdays=[1]),
                headers=who.auth,
            ).status_code
            == 404
        )
        assert (
            client.get(f"{BASE}/habits/{h}/schedule-versions", headers=who.auth).status_code == 404
        )
        assert client.get(f"{BASE}/habits/{h}/occurrences", headers=who.auth).status_code == 404
        assert client.get(f"{BASE}/habits/{h}/logs", headers=who.auth).status_code == 404
        assert api.log(who, h).status_code == 404
        assert client.get(f"{BASE}/occurrences/{occ['id']}", headers=who.auth).status_code == 404
        assert (
            client.post(f"{BASE}/occurrences/{occ['id']}/missed", headers=who.auth).status_code
            == 404
        )
        assert client.get(f"{BASE}/occurrences/today", headers=who.auth).json() == []


def test_other_tenants_cannot_touch_the_habit(api, client):
    owner = api.person()
    stranger = api.person()  # a different tenant
    habit = api.create_habit(owner)
    assert client.get(f"{BASE}/habits/{habit['id']}", headers=stranger.auth).status_code == 404
    assert client.get(f"{BASE}/habits", headers=stranger.auth).json() == []
    assert api.log(stranger, habit["id"]).status_code == 404


def test_identity_cannot_be_overridden_by_the_client(api, client):
    me, other = api.person(), api.person()
    api.create_habit(other)
    r = client.get(f"{BASE}/habits", headers={**me.auth, "X-Tenant-ID": other.tenant_id})
    assert r.status_code == 403 and r.json()["code"] == "TENANT_OVERRIDE"
    assert (
        client.get(f"{BASE}/habits?tenant_id={other.tenant_id}", headers=me.auth).status_code == 403
    )
    assert (
        client.get(f"{BASE}/habits", headers=me.auth).json() == []
    )  # body/query ignore, token rules
    body = {"name": "x", "schedule": api.schedule(), "user_id": other.user_id}
    assert client.post(f"{BASE}/habits", json=body, headers=me.auth).status_code == 422


def test_authentication_is_required_everywhere(client):
    some = str(uuid.uuid4())
    for method, path in (
        ("get", "/habits"), ("post", "/habits"), ("get", f"/habits/{some}"), ("patch", f"/habits/{some}"),
        ("post", f"/habits/{some}/archive"), ("patch", f"/habits/{some}/schedule"),
        ("get", f"/habits/{some}/occurrences"), ("post", f"/habits/{some}/logs"),
        ("get", f"/habits/{some}/logs"), ("get", "/occurrences/today"),
        ("post", f"/occurrences/{some}/missed"),
    ):  # fmt: skip
        r = getattr(client, method)(f"{BASE}{path}")
        assert r.status_code == 401, (method, path)
        assert r.headers["www-authenticate"] == "Bearer"


def test_update_changes_permitted_fields_and_can_clear_the_description(api, client):
    me = api.person()
    habit = api.create_habit(me, description="before")
    r = client.patch(
        f"{BASE}/habits/{habit['id']}", json={"name": "Renamed", "unit": "pages"}, headers=me.auth
    )
    assert r.status_code == 200
    assert (r.json()["name"], r.json()["unit"], r.json()["description"]) == (
        "Renamed",
        "pages",
        "before",
    )
    r = client.patch(f"{BASE}/habits/{habit['id']}", json={"description": None}, headers=me.auth)
    assert r.json()["description"] is None
    for bad in ({}, {"target_value": "5"}, {"status": "ARCHIVED"}, {"name": None}, {"name": ""}):
        assert (
            client.patch(f"{BASE}/habits/{habit['id']}", json=bad, headers=me.auth).status_code
            == 422
        )


def test_archival_preserves_history_and_blocks_further_changes(api, client, clock):
    me = api.person()
    habit = api.create_habit(me, name="Stretch")
    h = habit["id"]
    assert api.log(me, h).status_code == 201  # today's occurrence becomes DONE
    clock.advance(timedelta(days=1, hours=2))  # tomorrow: yesterday's day has closed
    r = client.post(f"{BASE}/habits/{h}/archive", headers=me.auth)
    assert r.status_code == 200 and r.json()["status"] == "ARCHIVED" and r.json()["archived_at"]
    remaining = api.occurrences(me, h, "2026-12-05", "2026-12-31")
    assert [o["local_date"] for o in remaining] == [
        "2026-12-05"
    ]  # only the logged, closed day survives
    assert remaining[0]["status"] == "DONE"
    logs = client.get(f"{BASE}/habits/{h}/logs", headers=me.auth).json()
    assert len(logs) == 1  # the activity log is preserved
    assert (
        client.get(f"{BASE}/habits", headers=me.auth).json() == []
    )  # default listing hides archived
    assert len(client.get(f"{BASE}/habits?status=ARCHIVED", headers=me.auth).json()) == 1
    assert len(client.get(f"{BASE}/habits?status=ALL", headers=me.auth).json()) == 1
    assert (
        client.post(f"{BASE}/habits/{h}/archive", headers=me.auth).status_code == 200
    )  # idempotent
    assert (
        client.patch(f"{BASE}/habits/{h}", json={"name": "x"}, headers=me.auth).json()["code"]
        == "HABIT_ARCHIVED"
    )
    r = client.patch(
        f"{BASE}/habits/{h}/schedule",
        json=api.schedule(frequency="WEEKLY_DAYS", weekdays=[2]),
        headers=me.auth,
    )
    assert r.status_code == 409 and r.json()["code"] == "HABIT_ARCHIVED"
    r = api.log(me, h)
    assert r.status_code == 409 and r.json()["code"] == "HABIT_ARCHIVED"
