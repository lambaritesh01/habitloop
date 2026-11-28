"""Tenant invitations: admin-only creation, single use, 7-day expiry, concurrency."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.integration
BASE = "/api/user/v1"


def _age_invitation(engine, invite_id: str, days: float) -> None:
    """Move creation AND expiry back together (keeps the 7-day CHECK constraint satisfied)."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE users.tenant_invitations SET created_at = created_at - make_interval(secs => :s),"
                " expires_at = expires_at - make_interval(secs => :s) WHERE id = :i"
            ),
            {"s": days * 86400, "i": invite_id},
        )


def test_administrator_creates_an_invitation_with_a_seven_day_expiry(api, client):
    admin = api.register_admin()
    r = client.post(f"{BASE}/tenants/me/invites", headers=admin.auth)
    assert r.status_code == 201
    data = r.json()
    assert len(data["token"]) >= 43 and data["share_path"] == f"/register?invite={data['token']}"
    expires = datetime.fromisoformat(data["expires_at"])
    delta = expires - datetime.now(UTC)
    assert timedelta(days=7) - timedelta(minutes=2) < delta <= timedelta(days=7)


def test_ordinary_member_cannot_create_or_list_invitations(api, client, metrics):
    admin = api.register_admin()
    member = api.register_member(api.invite(admin))
    for r in (
        client.post(f"{BASE}/tenants/me/invites", headers=member.auth),
        client.get(f"{BASE}/tenants/me/invites", headers=member.auth),
        client.get(f"{BASE}/tenants/me/members", headers=member.auth),
    ):
        assert r.status_code == 403 and r.json()["code"] == "INSUFFICIENT_ROLE"
    assert metrics.names().count("AuthorizationDenied") == 3


def test_invitation_token_is_stored_only_as_a_hash(api, client, migrator_engine):
    admin = api.register_admin()
    token = api.invite(admin)
    with migrator_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT token_hash FROM users.tenant_invitations WHERE tenant_id = :t"),
            {"t": admin.tenant_id},
        ).scalar_one()
    assert stored == hashlib.sha256(token.encode()).hexdigest() and stored != token


def test_listing_never_reveals_the_secret_and_reports_status(api, client):
    admin = api.register_admin()
    token = api.invite(admin)
    api.register_member(token)
    api.invite(admin)
    r = client.get(f"{BASE}/tenants/me/invites", headers=admin.auth)
    assert r.status_code == 200
    rows = r.json()
    assert sorted(x["status"] for x in rows) == ["PENDING", "REDEEMED"]
    assert token not in r.text
    for row in rows:
        assert set(row) == {"id", "created_by", "created_at", "expires_at", "status", "redeemed_by"}


def test_redemption_is_single_use(api, client):
    admin = api.register_admin()
    token = api.invite(admin)
    api.register_member(token)
    again = client.post(
        f"{BASE}/auth/register", json=api.payload({"mode": "join", "invite_token": token})
    )
    assert again.status_code == 409 and again.json()["code"] == "INVITATION_REDEEMED"


def test_unknown_invitation_is_rejected(api, client):
    r = client.post(
        f"{BASE}/auth/register",
        json=api.payload({"mode": "join", "invite_token": "this-token-was-never-issued-by-anyone"}),
    )
    assert r.status_code == 400 and r.json()["code"] == "INVITATION_INVALID"


def test_expired_invitation_is_rejected_and_stays_unused(api, client, migrator_engine):
    admin = api.register_admin()
    token = api.invite(admin)
    invite_id = client.get(f"{BASE}/tenants/me/invites", headers=admin.auth).json()[0]["id"]
    _age_invitation(migrator_engine, invite_id, 7.0001)  # just past the 7-day limit
    r = client.post(
        f"{BASE}/auth/register", json=api.payload({"mode": "join", "invite_token": token})
    )
    assert r.status_code == 410 and r.json()["code"] == "INVITATION_EXPIRED"
    listing = client.get(f"{BASE}/tenants/me/invites", headers=admin.auth).json()
    assert listing[0]["status"] == "EXPIRED" and listing[0]["redeemed_by"] is None


def test_invitation_still_works_just_inside_the_seven_days(api, client, migrator_engine):
    admin = api.register_admin()
    token = api.invite(admin)
    invite_id = client.get(f"{BASE}/tenants/me/invites", headers=admin.auth).json()[0]["id"]
    _age_invitation(migrator_engine, invite_id, 6.9)
    assert api.register_member(token).tenant_id == admin.tenant_id


def test_database_enforces_the_seven_day_expiry_and_single_use_shape(api, migrator_engine):
    admin = api.register_admin()
    h = "a" * 64
    with pytest.raises(DBAPIError), migrator_engine.begin() as conn:  # 10-day expiry rejected
        conn.execute(
            text(
                "INSERT INTO users.tenant_invitations (tenant_id, token_hash, created_by, expires_at)"
                " VALUES (:t, :h, :u, now() + interval '10 days')"
            ),
            {"t": admin.tenant_id, "h": h, "u": admin.user_id},
        )
    with pytest.raises(DBAPIError), migrator_engine.begin() as conn:  # redeemed_at without redeemer
        conn.execute(
            text(
                "INSERT INTO users.tenant_invitations (tenant_id, token_hash, created_by, redeemed_at)"
                " VALUES (:t, :h, :u, now())"
            ),
            {"t": admin.tenant_id, "h": "b" * 64, "u": admin.user_id},
        )


def test_concurrent_redemption_through_the_api_allows_exactly_one_success(
    api, app, db_urls, migrator_engine
):
    admin = api.register_admin()
    token = api.invite(admin)

    def attempt(_: int) -> tuple[int, str | None]:
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post(
                f"{BASE}/auth/register", json=api.payload({"mode": "join", "invite_token": token})
            )
            return r.status_code, r.json().get("code")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert [s for s, _ in results].count(201) == 1, results
    assert all(code == "INVITATION_REDEEMED" for s, code in results if s != 201), results
    with migrator_engine.connect() as conn:
        members = conn.execute(
            text("SELECT count(*) FROM users.users WHERE tenant_id = :t"), {"t": admin.tenant_id}
        ).scalar_one()
        redeemed = conn.execute(
            text(
                "SELECT count(*) FROM users.tenant_invitations WHERE tenant_id=:t AND redeemed_by IS NOT NULL"
            ),
            {"t": admin.tenant_id},
        ).scalar_one()
    assert members == 2 and redeemed == 1  # admin + exactly one new member


def test_concurrent_redemption_at_the_sql_function_level(api, db_urls, migrator_engine):
    admin = api.register_admin()
    token = api.invite(admin)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    engine = create_engine(db_urls[1], pool_size=10)

    def attempt(i: int) -> str:
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT users.register_with_invitation(:h, :e, 'Racer', :p, 'UTC')"),
                    {
                        "h": token_hash,
                        "e": f"race{i}-{admin.user_id[:8]}@example.test",
                        "p": "$argon2id$x",
                    },
                )
            return "ok"
        except DBAPIError as exc:
            return str(getattr(exc.orig, "sqlstate", "?"))

    try:
        with ThreadPoolExecutor(max_workers=10) as pool:
            outcomes = list(pool.map(attempt, range(10)))
    finally:
        engine.dispose()
    assert outcomes.count("ok") == 1 and outcomes.count("HL003") == 9, outcomes
