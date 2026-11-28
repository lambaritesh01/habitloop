"""Unit tests (no database): password hashing, tokens, request validation, key handling."""

from __future__ import annotations

import uuid
from typing import Any

import jwt
import pytest
from habitloop_common.auth import AuthSettings, verify_access_token
from habitloop_common.testing import generate_es256_keypair
from hl_user.schemas import LoginRequest, RegisterRequest
from hl_user.security import (
    PasswordService,
    TokenIssuer,
    email_digest,
    hash_token,
    load_private_key_pem,
    new_invitation_token,
    public_pem_from_private,
)
from hl_user.service import make_slug
from hl_user.settings import UserSettings
from pydantic import ValidationError

FAST = {"argon2_time_cost": 1, "argon2_memory_cost_kib": 8192, "argon2_parallelism": 1}


def _register_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "email": "someone@example.test",
        "password": "x" * 12,
        "display_name": "Someone",
        "timezone": "Europe/Berlin",
        "tenant": {"mode": "create", "name": "Acme Wellness"},
    }
    body.update(over)
    return body


# ---- password hashing -----------------------------------------------------------------------------
def test_password_is_hashed_with_argon2id_and_verifies() -> None:
    svc = PasswordService(UserSettings(**FAST))
    hashed = svc.hash("correct horse battery")
    assert hashed.startswith("$argon2id$")
    assert "correct horse battery" not in hashed
    assert svc.verify(hashed, "correct horse battery")
    assert not svc.verify(hashed, "wrong password!!")


def test_same_password_hashes_differently_and_garbage_hash_fails_closed() -> None:
    svc = PasswordService(UserSettings(**FAST))
    assert svc.hash("same password 1") != svc.hash("same password 1")
    assert svc.verify("not-a-hash", "anything") is False


# ---- invitation tokens ----------------------------------------------------------------------------------
def test_invitation_tokens_are_unique_high_entropy_and_stored_as_sha256() -> None:
    tokens = {new_invitation_token()[0] for _ in range(200)}
    assert len(tokens) == 200
    token, digest = new_invitation_token()
    assert len(token) >= 43  # 256 bits, urlsafe base64
    assert digest == hash_token(token)
    assert len(digest) == 64
    assert token not in digest


def test_email_digest_is_case_insensitive_and_hides_the_address() -> None:
    assert email_digest(" A@Example.Test ") == email_digest("a@example.test")
    assert "example" not in email_digest("a@example.test")


# ---- access tokens ------------------------------------------------------------------------------------------
def test_issued_token_carries_the_expected_claims_and_verifies() -> None:
    private, public = generate_es256_keypair()
    issuer = TokenIssuer(private, "habitloop-user", "habitloop-api", 900)
    user_id, tenant_id = uuid.uuid4(), uuid.uuid4()
    issued = issuer.issue(user_id, tenant_id, "TENANT_ADMIN")
    assert issued.expires_in == 900
    principal = verify_access_token(
        issued.access_token, AuthSettings(public, "habitloop-user", "habitloop-api")
    )
    assert (principal.user_id, principal.tenant_id, principal.role) == (
        user_id,
        tenant_id,
        "TENANT_ADMIN",
    )
    claims = jwt.decode(issued.access_token, options={"verify_signature": False})
    assert claims["exp"] - claims["iat"] == 900
    assert set(claims) >= {"iss", "aud", "sub", "tid", "role", "iat", "exp", "jti"}
    assert "password" not in claims and "email" not in claims


def test_token_ids_are_unique() -> None:
    private, _ = generate_es256_keypair()
    issuer = TokenIssuer(private, "i", "a", 60)
    jtis = {
        jwt.decode(
            issuer.issue(uuid.uuid4(), uuid.uuid4(), "MEMBER").access_token,
            options={"verify_signature": False},
        )["jti"]
        for _ in range(20)
    }
    assert len(jtis) == 20


# ---- key handling ---------------------------------------------------------------------------------------
def test_signing_key_loading_fails_closed() -> None:
    private, public = generate_es256_keypair()
    assert load_private_key_pem(UserSettings(jwt_private_key_pem=private)) == private
    assert load_private_key_pem(UserSettings()) is None
    assert load_private_key_pem(UserSettings(jwt_private_key_pem="not a key")) is None
    assert (
        load_private_key_pem(UserSettings(jwt_private_key_pem=public)) is None
    )  # public != private
    assert "BEGIN PUBLIC KEY" in public_pem_from_private(private)


def test_rsa_signing_key_is_rejected() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    rsa_pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode("ascii")
    )
    assert load_private_key_pem(UserSettings(jwt_private_key_pem=rsa_pem)) is None


def test_settings_do_not_reveal_secrets_in_repr() -> None:
    private, _ = generate_es256_keypair()
    assert "BEGIN" not in repr(UserSettings(jwt_private_key_pem=private))


# ---- request validation ----------------------------------------------------------------------------------
def test_valid_registration_payloads_parse() -> None:
    assert RegisterRequest(**_register_body()).tenant.mode == "create"
    join = RegisterRequest(**_register_body(tenant={"mode": "join", "invite_token": "t" * 43}))
    assert join.tenant.mode == "join"


@pytest.mark.parametrize(
    "override",
    [
        {"email": "not-an-email"},
        {"email": "a@b"},
        {"email": "x" * 250 + "@example.test"},
        {"password": "short"},
        {"password": "p" * 129},
        {"display_name": "a"},
        {"display_name": "has@sign"},
        {"display_name": "x" * 31},
        {"timezone": "Mars/Olympus"},
        {"timezone": ""},
        {"tenant": {"mode": "create", "name": "x"}},
        {"tenant": {"mode": "join", "invite_token": "short"}},
        {"tenant": {"mode": "other"}},
        {"tenant": {"mode": "create", "name": "ok name", "tenant_id": str(uuid.uuid4())}},
        {"tenant_id": str(uuid.uuid4())},
        {"role": "TENANT_ADMIN"},
    ],
)
def test_invalid_registration_payloads_are_rejected(override: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RegisterRequest(**_register_body(**override))


def test_login_request_forbids_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        LoginRequest(email="a@b.co", password="x", tenant_id=str(uuid.uuid4()))  # type: ignore[call-arg]


def test_slug_is_url_safe_and_unique_per_call() -> None:
    a, b = make_slug("Acme Wellness!!"), make_slug("Acme Wellness!!")
    assert a != b
    assert a.startswith("acme-wellness-")
    assert make_slug("***").startswith("tenant-")
    assert all(c.isalnum() or c == "-" for c in a)
