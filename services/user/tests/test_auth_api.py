"""Authentication through the real API: login, token validation, lockout, no secret exposure."""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from sqlalchemy import text

pytestmark = pytest.mark.integration
BASE = "/api/user/v1"


def test_login_issues_a_short_lived_bearer_token_that_opens_the_profile(api, client):
    admin = api.register_admin()
    r = client.post(f"{BASE}/auth/login", json={"email": admin.email, "password": api.password})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 900
    claims = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["sub"] == admin.user_id and claims["tid"] == admin.tenant_id
    assert claims["exp"] - claims["iat"] == 900
    me = client.get(f"{BASE}/users/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    assert me.json()["id"] == admin.user_id and me.json()["email"] == admin.email


def test_login_is_case_insensitive_on_email(api, client):
    admin = api.register_admin()
    r = client.post(
        f"{BASE}/auth/login", json={"email": admin.email.upper(), "password": api.password}
    )
    assert r.status_code == 200


def test_bad_password_and_unknown_user_are_indistinguishable(api, client, metrics):
    admin = api.register_admin()
    bad = client.post(
        f"{BASE}/auth/login", json={"email": admin.email, "password": "wrong-password-1"}
    )
    unknown = client.post(
        f"{BASE}/auth/login", json={"email": api.email(), "password": "wrong-password-1"}
    )
    assert bad.status_code == unknown.status_code == 401

    def strip(j):
        return {k: v for k, v in j.items() if k != "correlation_id"}

    assert strip(bad.json()) == strip(unknown.json())
    assert bad.json()["code"] == "INVALID_CREDENTIALS"
    assert bad.headers["www-authenticate"] == "Bearer"
    reasons = [d["Reason"] for n, _, d in metrics.events if n == "AuthFailure"]
    assert reasons == ["bad_password", "unknown_user"]  # distinguished internally only


@pytest.mark.parametrize(
    "endpoint",
    ["/users/me", "/tenants/me", "/tenants/me/members", "/tenants/me/invites"],
)
def test_protected_endpoints_require_credentials(client, endpoint):
    r = client.get(f"{BASE}{endpoint}")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert client.post(f"{BASE}/tenants/me/invites").status_code == 401


def test_forged_expired_and_mismatched_tokens_are_rejected(api, client, keypair):
    admin = api.register_admin()
    ids = {"user_id": admin.user_id, "tenant_id": admin.tenant_id}
    other_private = generate_es256_keypair()[0]
    bad = {
        "signed by another key": sign_test_token(other_private, **ids),
        "expired": sign_test_token(keypair[0], now=int(time.time()) - 7200, **ids),
        "wrong audience": sign_test_token(keypair[0], audience="other-api", **ids),
        "wrong issuer": sign_test_token(keypair[0], issuer="not-us", **ids),
        "alg none": jwt.encode(
            {"sub": admin.user_id, "tid": admin.tenant_id, "role": "TENANT_ADMIN"}, None, "none"
        ),
        "garbage": "abc.def.ghi",
    }
    for label, token in bad.items():
        r = client.get(f"{BASE}/users/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401, label
    expired = client.get(
        f"{BASE}/users/me", headers={"Authorization": f"Bearer {bad['expired']}"}
    ).json()
    assert expired["code"] == "TOKEN_EXPIRED"


def test_tampered_token_payload_cannot_change_identity(api, client):
    victim = api.register_admin()
    attacker = api.register_admin()
    header, payload, sig = attacker.token.split(".")
    import base64
    import json

    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["sub"], claims["tid"] = victim.user_id, victim.tenant_id
    forged_payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    r = client.get(
        f"{BASE}/users/me", headers={"Authorization": f"Bearer {header}.{forged_payload}.{sig}"}
    )
    assert r.status_code == 401


def test_validly_signed_token_for_a_nonexistent_user_cannot_read_anything(api, client, keypair):
    admin = api.register_admin()
    ghost = sign_test_token(keypair[0], tenant_id=admin.tenant_id, role="TENANT_ADMIN")
    r = client.get(f"{BASE}/users/me", headers={"Authorization": f"Bearer {ghost}"})
    assert r.status_code == 401 and r.json()["code"] == "ACCOUNT_UNAVAILABLE"


def test_responses_never_expose_hashes_or_internal_security_fields(api, client):
    admin = api.register_admin()
    member = api.register_member(api.invite(admin))
    api.invite(admin)
    texts = [
        client.get(f"{BASE}{p}", headers=admin.auth).text
        for p in ("/users/me", "/tenants/me", "/tenants/me/members", "/tenants/me/invites")
    ] + [client.get(f"{BASE}/users/me", headers=member.auth).text]
    joined = "\n".join(texts).lower()
    for forbidden in ("argon2", "password", "token_hash", "failed_login", "locked_until"):
        assert forbidden not in joined, forbidden


def test_five_failed_logins_lock_the_account_without_revealing_it(
    api, client, migrator_engine, metrics
):
    admin = api.register_admin()
    for _ in range(5):
        assert (
            client.post(
                f"{BASE}/auth/login", json={"email": admin.email, "password": "nope-nope-nope"}
            )
        ).status_code == 401
    with migrator_engine.connect() as conn:
        locked = conn.execute(
            text("SELECT locked_until > now() FROM users.users WHERE id = :u"), {"u": admin.user_id}
        ).scalar_one()
    assert locked is True
    r = client.post(f"{BASE}/auth/login", json={"email": admin.email, "password": api.password})
    assert r.status_code == 401 and r.json()["code"] == "INVALID_CREDENTIALS"  # generic
    assert ("AuthFailure", 1, {"Reason": "account_locked"}) in metrics.events
    with migrator_engine.begin() as conn:  # an operator clears the lock
        conn.execute(
            text(
                "UPDATE users.users SET locked_until = NULL, failed_login_count = 0 WHERE id = :u"
            ),
            {"u": admin.user_id},
        )
    assert (
        client.post(
            f"{BASE}/auth/login", json={"email": admin.email, "password": api.password}
        ).status_code
        == 200
    )


def test_successful_login_resets_the_failure_counter(api, client, migrator_engine):
    admin = api.register_admin()
    for _ in range(3):
        client.post(f"{BASE}/auth/login", json={"email": admin.email, "password": "nope-nope-nope"})
    assert (
        client.post(
            f"{BASE}/auth/login", json={"email": admin.email, "password": api.password}
        ).status_code
        == 200
    )
    with migrator_engine.connect() as conn:
        count = conn.execute(
            text("SELECT failed_login_count FROM users.users WHERE id = :u"), {"u": admin.user_id}
        ).scalar_one()
    assert count == 0


def test_inactive_user_cannot_log_in_and_existing_tokens_stop_working(api, client, migrator_engine):
    admin = api.register_admin()
    member = api.register_member(api.invite(admin))
    with migrator_engine.begin() as conn:
        conn.execute(
            text("UPDATE users.users SET status='INACTIVE' WHERE id=:u"), {"u": member.user_id}
        )
    assert (
        client.post(
            f"{BASE}/auth/login", json={"email": member.email, "password": api.password}
        ).status_code
        == 401
    )
    assert client.get(f"{BASE}/users/me", headers=member.auth).status_code == 401


def test_login_validation_rejects_unknown_fields(client):
    r = client.post(
        f"{BASE}/auth/login",
        json={"email": "a@example.test", "password": "x", "tenant_id": str(uuid.uuid4())},
    )
    assert r.status_code == 422
