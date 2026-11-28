"""Shared authentication plumbing: token verification and the FastAPI dependencies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any

import jwt
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from habitloop_common.auth import (
    AuthSettings,
    Principal,
    TokenError,
    get_principal,
    require_admin,
    verify_access_token,
)
from habitloop_common.errors import install_error_handlers
from habitloop_common.metrics import RecordingMetrics
from habitloop_common.testing import generate_es256_keypair, sign_test_token

PRIVATE, PUBLIC = generate_es256_keypair()
OTHER_PRIVATE, _ = generate_es256_keypair()
SETTINGS = AuthSettings(PUBLIC, "habitloop-user", "habitloop-api")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _claims(**over: Any) -> dict[str, Any]:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": "habitloop-user", "aud": "habitloop-api", "sub": str(uuid.uuid4()),
        "tid": str(uuid.uuid4()), "role": "MEMBER", "iat": now, "exp": now + 900, "jti": "j1",
    }  # fmt: skip
    claims.update(over)
    return claims


def test_valid_token_yields_principal() -> None:
    uid, tid = str(uuid.uuid4()), str(uuid.uuid4())
    p = verify_access_token(
        sign_test_token(PRIVATE, user_id=uid, tenant_id=tid, role="TENANT_ADMIN"), SETTINGS
    )
    assert (str(p.user_id), str(p.tenant_id), p.role, p.is_admin) == (
        uid,
        tid,
        "TENANT_ADMIN",
        True,
    )


@pytest.mark.parametrize(
    ("label", "token", "reason"),
    [
        ("signed by another key", sign_test_token(OTHER_PRIVATE), "invalid"),
        ("expired", sign_test_token(PRIVATE, now=int(time.time()) - 7200), "expired"),
        ("wrong audience", sign_test_token(PRIVATE, audience="someone-else"), "invalid"),
        ("wrong issuer", sign_test_token(PRIVATE, issuer="evil"), "invalid"),
        ("missing tenant claim", sign_test_token(PRIVATE, tid=None), "invalid"),
        ("missing jti", sign_test_token(PRIVATE, jti=None), "invalid"),
        ("tenant claim not a uuid", sign_test_token(PRIVATE, tid="tenant-1"), "invalid"),
        ("unknown role", sign_test_token(PRIVATE, role="SUPERUSER"), "invalid"),
        ("garbage", "not.a.jwt", "invalid"),
        ("empty segments", "..", "invalid"),
    ],
)
def test_bad_tokens_are_rejected(label: str, token: str, reason: str) -> None:
    with pytest.raises(TokenError) as exc:
        verify_access_token(token, SETTINGS)
    assert exc.value.reason == reason, label


def test_tampered_payload_is_rejected() -> None:
    header, payload, signature = sign_test_token(PRIVATE).split(".")
    forged = json.loads(base64.urlsafe_b64decode(payload + "=="))
    forged["role"] = "TENANT_ADMIN"
    forged["tid"] = str(uuid.uuid4())
    with pytest.raises(TokenError):
        verify_access_token(f"{header}.{_b64(json.dumps(forged).encode())}.{signature}", SETTINGS)


def test_alg_none_is_rejected() -> None:
    token = jwt.encode(_claims(), None, algorithm="none")  # type: ignore[arg-type]
    with pytest.raises(TokenError):
        verify_access_token(token, SETTINGS)


def test_hs256_signed_with_the_public_key_is_rejected() -> None:
    """Classic algorithm-confusion attack: HMAC-sign using the public key bytes as the secret."""
    signing_input = (
        _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        + "."
        + _b64(json.dumps(_claims()).encode())
    )
    sig = hmac.new(PUBLIC.encode(), signing_input.encode(), hashlib.sha256).digest()
    with pytest.raises(TokenError):
        verify_access_token(f"{signing_input}.{_b64(sig)}", SETTINGS)


# ---- FastAPI dependencies ------------------------------------------------------------------------------------
def _app(configured: bool = True) -> tuple[FastAPI, RecordingMetrics]:
    app = FastAPI()
    install_error_handlers(app)
    metrics = RecordingMetrics()
    app.state.metrics = metrics
    app.state.auth_settings = SETTINGS if configured else None

    @app.get("/who")
    def who(p: Principal = Depends(get_principal)) -> dict[str, str]:
        return {"user": str(p.user_id), "tenant": str(p.tenant_id), "role": p.role}

    @app.get("/admin")
    def admin(p: Principal = Depends(require_admin)) -> dict[str, str]:
        return {"tenant": str(p.tenant_id)}

    return app, metrics


def test_missing_credentials_yield_401_with_challenge() -> None:
    app, metrics = _app()
    r = TestClient(app).get("/who")
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["code"] == "AUTH_REQUIRED"
    assert metrics.names() == ["AuthFailure"]


def test_expired_and_invalid_tokens_are_distinguished_but_not_detailed() -> None:
    app, _ = _app()
    client = TestClient(app)
    old = sign_test_token(PRIVATE, now=int(time.time()) - 7200)
    assert (
        client.get("/who", headers={"Authorization": f"Bearer {old}"}).json()["code"]
        == "TOKEN_EXPIRED"
    )
    bad = sign_test_token(OTHER_PRIVATE)
    r = client.get("/who", headers={"Authorization": f"Bearer {bad}"})
    assert (r.status_code, r.json()["code"]) == (401, "TOKEN_INVALID")
    assert "signature" not in r.text.lower()


def test_non_bearer_scheme_is_rejected() -> None:
    app, _ = _app()
    assert (
        TestClient(app).get("/who", headers={"Authorization": "Basic Zm9vOmJhcg=="}).status_code
        == 401
    )


def test_unconfigured_service_fails_closed_with_503() -> None:
    app, _ = _app(configured=False)
    r = TestClient(app).get("/who", headers={"Authorization": f"Bearer {sign_test_token(PRIVATE)}"})
    assert r.status_code == 503


def test_role_is_enforced_and_denial_is_counted() -> None:
    app, metrics = _app()
    client = TestClient(app)
    member = sign_test_token(PRIVATE, role="MEMBER")
    assert client.get("/admin", headers={"Authorization": f"Bearer {member}"}).status_code == 403
    admin = sign_test_token(PRIVATE, role="TENANT_ADMIN")
    assert client.get("/admin", headers={"Authorization": f"Bearer {admin}"}).status_code == 200
    assert "AuthorizationDenied" in metrics.names()


def test_tenant_override_attempts_are_rejected_but_matching_values_are_tolerated() -> None:
    app, metrics = _app()
    client = TestClient(app)
    tid, other = str(uuid.uuid4()), str(uuid.uuid4())
    auth = {"Authorization": f"Bearer {sign_test_token(PRIVATE, tenant_id=tid)}"}
    assert client.get("/who", headers={**auth, "X-Tenant-ID": other}).status_code == 403
    assert client.get("/who", headers={**auth, "X-Tenant": other}).status_code == 403
    assert client.get(f"/who?tenant_id={other}", headers=auth).status_code == 403
    assert client.get("/who", headers={**auth, "X-Tenant-ID": tid}).json()["tenant"] == tid
    assert metrics.names().count("AuthorizationDenied") == 3
