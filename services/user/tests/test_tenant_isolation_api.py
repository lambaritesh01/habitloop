"""Tenant isolation at the API layer (database-layer evidence is in test_db_isolation.py)."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration
BASE = "/api/user/v1"


@pytest.fixture
def world(api):
    """Two independent tenants: A has an admin and a member, B has an admin."""
    a_admin = api.register_admin("Alpha Co")
    a_member = api.register_member(api.invite(a_admin))
    b_admin = api.register_admin("Bravo Co")
    return a_admin, a_member, b_admin


def test_each_user_sees_only_their_own_tenant(client, world):
    a_admin, a_member, b_admin = world
    assert client.get(f"{BASE}/tenants/me", headers=a_admin.auth).json()["name"] == "Alpha Co"
    assert client.get(f"{BASE}/tenants/me", headers=a_member.auth).json()["name"] == "Alpha Co"
    b = client.get(f"{BASE}/tenants/me", headers=b_admin.auth).json()
    assert b["name"] == "Bravo Co" and b["member_count"] == 1 and b["id"] == b_admin.tenant_id


def test_member_listing_never_crosses_tenants(client, world):
    a_admin, a_member, b_admin = world
    a_rows = client.get(f"{BASE}/tenants/me/members", headers=a_admin.auth).json()
    b_rows = client.get(f"{BASE}/tenants/me/members", headers=b_admin.auth).json()
    assert {r["email"] for r in a_rows} == {a_admin.email, a_member.email}
    assert {r["email"] for r in b_rows} == {b_admin.email}
    assert b_admin.email not in str(a_rows) and a_admin.email not in str(b_rows)


def test_invitations_are_tenant_private(api, client, world):
    a_admin, _, b_admin = world
    api.invite(a_admin)
    assert client.get(f"{BASE}/tenants/me/invites", headers=b_admin.auth).json() == []
    assert len(client.get(f"{BASE}/tenants/me/invites", headers=a_admin.auth).json()) == 2


@pytest.mark.parametrize("header", ["X-Tenant-ID", "X-Tenant"])
def test_tenant_header_cannot_override_the_authenticated_tenant(client, world, header):
    a_admin, _, b_admin = world
    for path in ("/tenants/me", "/tenants/me/members", "/users/me"):
        r = client.get(f"{BASE}{path}", headers={**b_admin.auth, header: a_admin.tenant_id})
        assert r.status_code == 403, path
        assert r.json()["code"] == "TENANT_OVERRIDE"
        assert a_admin.tenant_id not in r.text


def test_tenant_query_parameter_cannot_override_the_authenticated_tenant(client, world):
    a_admin, _, b_admin = world
    for key in ("tenant_id", "tenant"):
        r = client.get(f"{BASE}/tenants/me?{key}={a_admin.tenant_id}", headers=b_admin.auth)
        assert r.status_code == 403


def test_asserting_your_own_tenant_is_harmless(client, world):
    _, _, b_admin = world
    r = client.get(f"{BASE}/tenants/me", headers={**b_admin.auth, "X-Tenant-ID": b_admin.tenant_id})
    assert r.status_code == 200 and r.json()["id"] == b_admin.tenant_id


def test_tenant_identifiers_in_request_bodies_are_rejected(api, client, world):
    a_admin, _, b_admin = world
    r = client.post(
        f"{BASE}/tenants/me/invites", headers=b_admin.auth, json={"tenant_id": a_admin.tenant_id}
    )
    # the endpoint takes no body: the identifier is simply never read, and the invite is B's
    assert r.status_code == 201
    mine = client.get(f"{BASE}/tenants/me/invites", headers=b_admin.auth).json()
    assert [row["id"] for row in mine] == [r.json()["id"]]
    assert mine[0]["created_by"] == b_admin.user_id
    theirs = client.get(f"{BASE}/tenants/me/invites", headers=a_admin.auth).json()
    assert r.json()["id"] not in [
        row["id"] for row in theirs
    ]  # A only has its own (redeemed) invite
    assert all(row["created_by"] == a_admin.user_id for row in theirs)
    reg = client.post(
        f"{BASE}/auth/register",
        json=api.payload({"mode": "create", "name": "Sneaky Co"}, tenant_id=a_admin.tenant_id),
    )
    assert reg.status_code == 422


def test_token_for_tenant_a_cannot_act_inside_tenant_b_even_with_b_user_ids(client, world, keypair):
    from habitloop_common.testing import sign_test_token

    a_admin, _, b_admin = world
    forged = sign_test_token(
        keypair[0], user_id=b_admin.user_id, tenant_id=a_admin.tenant_id, role="TENANT_ADMIN"
    )
    r = client.get(f"{BASE}/users/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401  # b's user id does not exist inside tenant A
    r = client.get(f"{BASE}/tenants/me/members", headers={"Authorization": f"Bearer {forged}"})
    assert {m["email"] for m in r.json()} == {a_admin.email, world[1].email}  # still only tenant A
    assert b_admin.email not in r.text
