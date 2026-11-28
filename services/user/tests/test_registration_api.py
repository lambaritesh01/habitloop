"""Registration (both onboarding paths) through the real API and a real PostgreSQL."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration
BASE = "/api/user/v1"


def test_new_tenant_registration_creates_tenant_and_administrator(api, client, migrator_engine):
    name = "Acme " + uuid.uuid4().hex[:8]
    body = api.payload({"mode": "create", "name": name})
    r = client.post(f"{BASE}/auth/register", json=body)
    assert r.status_code == 201, r.text
    data = r.json()
    api._account(data, api.password)  # register for cleanup
    assert set(data) == {"user", "tenant"}
    assert data["user"]["role"] == "TENANT_ADMIN"
    assert data["user"]["tenant_id"] == data["tenant"]["id"]
    assert data["tenant"]["name"] == name
    assert data["tenant"]["slug"].startswith("acme-")
    assert data["user"]["email"] == body["email"]
    # nothing sensitive leaves the service
    assert (
        "password" not in r.text.lower() and "argon2" not in r.text and "hash" not in r.text.lower()
    )
    # persisted password is an Argon2id hash, never the plaintext
    with migrator_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT password_hash FROM users.users WHERE id = :id"), {"id": data["user"]["id"]}
        ).scalar_one()
    assert stored.startswith("$argon2id$") and api.password not in stored


def test_second_user_joins_existing_tenant_through_invitation(api, client):
    admin = api.register_admin()
    member = api.register_member(api.invite(admin))
    assert member.tenant_id == admin.tenant_id
    assert member.role == "MEMBER"
    info = client.get(f"{BASE}/tenants/me", headers=member.auth).json()
    assert info["member_count"] == 2 and info["my_role"] == "MEMBER"
    assert info["id"] == admin.tenant_id


@pytest.mark.parametrize("variant", ["same", "upper", "padded"])
def test_duplicate_registration_is_rejected_case_insensitively(api, client, variant):
    admin = api.register_admin()
    email = {"same": admin.email, "upper": admin.email.upper(), "padded": f"  {admin.email}  "}[
        variant
    ]
    r = client.post(
        f"{BASE}/auth/register",
        json=api.payload({"mode": "create", "name": "Dup " + uuid.uuid4().hex[:6]}, email=email),
    )
    assert r.status_code == 409
    assert r.json()["code"] == "EMAIL_ALREADY_REGISTERED"


def test_failed_registration_leaves_no_orphan_tenant(api, client, migrator_engine):
    admin = api.register_admin()
    orphan = "Orphan " + uuid.uuid4().hex[:8]
    r = client.post(
        f"{BASE}/auth/register",
        json=api.payload({"mode": "create", "name": orphan}, email=admin.email),
    )
    assert r.status_code == 409
    with migrator_engine.connect() as conn:
        leftover = conn.execute(
            text("SELECT count(*) FROM users.tenants WHERE name = :n"), {"n": orphan}
        ).scalar_one()
    assert leftover == 0  # tenant + user are created in one transaction


@pytest.mark.parametrize(
    "override",
    [
        {"email": "nope"},
        {"password": "short"},
        {"display_name": "bad@name"},
        {"timezone": "Not/AZone"},
        {"tenant": {"mode": "create"}},
        {"tenant": {"mode": "create", "name": "Fine Name", "tenant_id": str(uuid.uuid4())}},
        {"tenant_id": str(uuid.uuid4())},
        {"role": "TENANT_ADMIN"},
    ],
)
def test_invalid_payloads_are_rejected_without_touching_the_database(
    api, client, migrator_engine, override
):
    body = api.payload({"mode": "create", "name": "Valid " + uuid.uuid4().hex[:6]})
    body.update(override)
    r = client.post(f"{BASE}/auth/register", json=body)
    assert r.status_code == 422
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["errors"]
    with migrator_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM users.users WHERE email_normalized = lower(:e)"),
                {"e": body["email"]},
            ).scalar_one()
            == 0
        )


def test_exactly_one_membership_per_user_is_enforced_by_the_database(api, client, migrator_engine):
    admin_a = api.register_admin()
    admin_b = api.register_admin()
    # (1) an existing user's email cannot be used to join a second tenant: nothing is consumed
    token_b = api.invite(admin_b)
    r = client.post(
        f"{BASE}/auth/register",
        json=api.payload({"mode": "join", "invite_token": token_b}, email=admin_a.email),
    )
    assert r.status_code == 409 and r.json()["code"] == "EMAIL_ALREADY_REGISTERED"
    assert api.register_member(token_b).tenant_id == admin_b.tenant_id  # invitation still usable
    # (2) tenant membership is mandatory ...
    with pytest.raises(DBAPIError), migrator_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users.users (tenant_id, email, display_name, password_hash, role, timezone)"
                " VALUES (NULL, 'x@example.test', 'Nobody', '$argon2id$x', 'MEMBER', 'UTC')"
            )
        )
    # (3) ... and immutable: a user cannot be moved to another tenant
    with pytest.raises(DBAPIError) as moved, migrator_engine.begin() as conn:
        conn.execute(
            text("UPDATE users.users SET tenant_id = :t WHERE id = :u"),
            {"t": admin_b.tenant_id, "u": admin_a.user_id},
        )
    assert getattr(moved.value.orig, "sqlstate", None) == "HL010"


def test_database_rejects_a_plaintext_password_hash(migrator_engine, api):
    admin = api.register_admin()
    with pytest.raises(DBAPIError), migrator_engine.begin() as conn:
        conn.execute(
            text("UPDATE users.users SET password_hash = 'plaintext-password' WHERE id = :u"),
            {"u": admin.user_id},
        )
