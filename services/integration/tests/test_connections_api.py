"""Partner management: authentication, ownership, habit association, disconnection and secret handling."""

from __future__ import annotations

import logging

import pytest

pytestmark = pytest.mark.integration
IB = "/api/integration/v1"


def test_partner_discovery_needs_a_token_and_lists_habitloop_connect(client, world):
    assert client.get(f"{IB}/partners").status_code == 401
    me = world.person()
    r = client.get(f"{IB}/partners", headers=me.auth)
    assert r.status_code == 200
    assert [p["code"] for p in r.json()] == ["habitloop-connect"]
    assert r.json()[0]["signature_scheme"] == "hmac-sha256-v1"


def test_connecting_returns_the_signing_secret_once_and_never_again(client, world, rows):
    me = world.person()
    created = world.connect(me)
    assert created["status"] == "ACTIVE" and created["habit_id"] is None
    assert created["key_id"] == created["id"] and created["signing_secret"].startswith("hlc_")
    for response in (
        client.get(f"{IB}/connections", headers=me.auth),
        client.get(f"{IB}/connections/{created['id']}", headers=me.auth),
    ):
        assert (
            created["signing_secret"] not in response.text and "signing_secret" not in response.text
        )
    stored = rows("SELECT * FROM integration.connections WHERE id = :i", i=created["id"])[0]
    assert created["signing_secret"] not in str(stored) and not any(
        "hlc_" in str(v) for v in stored.values()
    )


def test_the_secret_is_derived_not_stored_and_differs_per_connection(world):
    a, b = world.person(), world.person()
    assert world.connect(a)["signing_secret"] != world.connect(b)["signing_secret"]


def test_a_second_active_connection_to_the_same_partner_is_refused(client, world):
    me = world.person()
    world.connect(me)
    r = client.post(
        f"{IB}/connections", json={"partner_code": "habitloop-connect"}, headers=me.auth
    )
    assert r.status_code == 409 and r.json()["code"] == "CONNECTION_EXISTS"


def test_an_unknown_partner_is_refused(client, world):
    r = client.post(
        f"{IB}/connections", json={"partner_code": "no-such-partner"}, headers=world.person().auth
    )
    assert r.status_code == 422 and r.json()["code"] == "UNKNOWN_PARTNER"


def test_identity_is_never_accepted_from_the_request(client, world):
    me = world.person()
    other = world.person()
    r = client.post(
        f"{IB}/connections",
        json={"partner_code": "habitloop-connect", "user_id": other.user_id},
        headers=me.auth,
    )
    assert r.status_code == 422
    r = client.post(
        f"{IB}/connections",
        json={"partner_code": "habitloop-connect"},
        headers={**me.auth, "X-Tenant-Id": other.tenant_id},
    )
    assert r.status_code == 403 and r.json()["code"] == "TENANT_OVERRIDE"


def test_other_users_and_tenants_cannot_see_or_change_a_connection(client, world):
    owner = world.person()
    colleague = world.person(owner.tenant_id)
    stranger = world.person()
    conn = world.connect(owner)
    habit = world.habit(colleague)
    for who in (colleague, stranger):  # same-tenant colleague AND another tenant
        assert client.get(f"{IB}/connections/{conn['id']}", headers=who.auth).status_code == 404
        assert client.get(f"{IB}/connections", headers=who.auth).json() == []
        assert (
            client.put(
                f"{IB}/connections/{conn['id']}/habit", json={"habit_id": habit}, headers=who.auth
            ).status_code
            == 404
        )
        assert (
            client.post(f"{IB}/connections/{conn['id']}/disconnect", headers=who.auth).status_code
            == 404
        )
    assert (
        client.get(f"{IB}/connections/{conn['id']}", headers=owner.auth).json()["status"]
        == "ACTIVE"
    )


def test_a_habit_must_belong_to_the_caller_and_be_active(client, world):
    me = world.person()
    colleague = world.person(me.tenant_id)
    stranger = world.person()
    conn = world.connect(me)
    url = f"{IB}/connections/{conn['id']}/habit"
    for foreign in (
        world.habit(colleague),
        world.habit(stranger),
    ):  # same-tenant and cross-tenant habits
        r = client.put(url, json={"habit_id": foreign}, headers=me.auth)
        assert r.status_code == 404 and r.json()["code"] == "HABIT_NOT_FOUND"
    import uuid

    assert client.put(url, json={"habit_id": str(uuid.uuid4())}, headers=me.auth).status_code == 404
    mine = world.habit(me, target="45", unit="steps")
    r = client.put(url, json={"habit_id": mine}, headers=me.auth)
    assert r.status_code == 200
    body = r.json()
    assert (
        body["habit_id"] == mine
        and body["habit_unit"] == "steps"
        and float(body["habit_target"]) == 45.0
    )
    archived = world.habit(me)
    assert world.activity.post(
        f"/api/activity/v1/habits/{archived}/archive", headers=me.auth
    ).status_code in (200, 201)
    r = client.put(url, json={"habit_id": archived}, headers=me.auth)
    assert r.status_code == 409 and r.json()["code"] == "HABIT_ARCHIVED"


def test_mapping_fails_closed_when_activity_is_unreachable(client, world, lookup):
    me = world.person()
    conn = world.connect(me)
    habit = world.habit(me)
    lookup.down = True
    r = client.put(
        f"{IB}/connections/{conn['id']}/habit", json={"habit_id": habit}, headers=me.auth
    )
    assert r.status_code == 503 and r.json()["code"] == "UPSTREAM_UNAVAILABLE"
    assert client.get(f"{IB}/connections/{conn['id']}", headers=me.auth).json()["habit_id"] is None


def test_the_token_is_forwarded_only_to_activity_and_never_stored(client, world, rows):
    me = world.person()
    conn, _habit = world.mapped(me)
    stored = str(rows("SELECT * FROM integration.connections WHERE id = :i", i=conn["id"])[0])
    assert me.token not in stored


def test_disconnecting_is_idempotent_and_blocks_mapping(client, world):
    me = world.person()
    conn, _ = world.mapped(me)
    first = client.post(f"{IB}/connections/{conn['id']}/disconnect", headers=me.auth)
    again = client.post(f"{IB}/connections/{conn['id']}/disconnect", headers=me.auth)
    assert first.status_code == again.status_code == 200
    assert (
        first.json()["status"] == "REVOKED"
        and first.json()["revoked_at"] == again.json()["revoked_at"]
    )
    r = client.put(
        f"{IB}/connections/{conn['id']}/habit", json={"habit_id": world.habit(me)}, headers=me.auth
    )
    assert r.status_code == 409 and r.json()["code"] == "CONNECTION_INACTIVE"
    assert (
        client.post(
            f"{IB}/connections", json={"partner_code": "habitloop-connect"}, headers=me.auth
        ).status_code
        == 201
    )


def test_connecting_fails_closed_without_a_partner_signing_key(make_integration_app, world):
    from fastapi.testclient import TestClient

    with TestClient(make_integration_app(master=None), raise_server_exceptions=False) as c:
        r = c.post(
            f"{IB}/connections",
            json={"partner_code": "habitloop-connect"},
            headers=world.person().auth,
        )
        assert r.status_code == 503 and r.json()["code"] == "NOT_CONFIGURED"
        assert c.get("/api/integration/health/ready").status_code == 503


def test_audit_logs_never_contain_secrets_or_tokens(client, world, caplog):
    caplog.set_level(logging.INFO)
    me = world.person()
    conn, _ = world.mapped(me)
    world.send(conn)
    text_out = "\n".join(r.getMessage() + str(getattr(r, "__dict__", "")) for r in caplog.records)
    assert conn["signing_secret"] not in text_out and me.token not in text_out


def test_events_history_is_scoped_to_the_caller(client, world):
    me, colleague = world.person(), None
    colleague = world.person(me.tenant_id)
    conn, _ = world.mapped(me)
    assert world.send(conn).status_code == 202
    mine = client.get(f"{IB}/events", headers=me.auth).json()
    assert len(mine) == 1 and mine[0]["status"] == "RECEIVED" and "payload" not in mine[0]
    assert client.get(f"{IB}/events", headers=colleague.auth).json() == []
    assert client.get(f"{IB}/events", headers=world.person().auth).json() == []
    assert client.get(f"{IB}/events/{mine[0]['id']}", headers=colleague.auth).status_code == 404
    assert client.get(f"{IB}/events?status=DEAD", headers=me.auth).json() == []
    assert client.get(f"{IB}/events?limit=0", headers=me.auth).status_code == 422
