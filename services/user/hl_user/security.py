"""Password hashing, invitation tokens and access-token issuance (User Service only)."""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from habitloop_common.auth import ALGORITHM

from .settings import UserSettings


class PasswordService:
    """Argon2id hashing. ``dummy_verify`` keeps unknown-user logins as slow as real ones."""

    def __init__(self, settings: UserSettings) -> None:
        self._hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost_kib,
            parallelism=settings.argon2_parallelism,
        )
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(16))

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def dummy_verify(self, password: str) -> None:
        self.verify(self._dummy_hash, password)


def hash_token(token: str) -> str:
    """SHA-256 hex digest of a high-entropy token (no slow hash needed); only this is stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_invitation_token() -> tuple[str, str]:
    """Return (plaintext token, stored hash). The plaintext is shown to the administrator once."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def email_digest(email: str) -> str:
    """Short, non-reversible tag for log correlation without writing the address itself."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class IssuedToken:
    access_token: str
    expires_in: int


class TokenIssuer:
    def __init__(self, private_key_pem: str, issuer: str, audience: str, ttl_seconds: int) -> None:
        self._private_key_pem = private_key_pem
        self._issuer = issuer
        self._audience = audience
        self._ttl = ttl_seconds

    def issue(
        self, user_id: uuid.UUID, tenant_id: uuid.UUID, role: str, now: int | None = None
    ) -> IssuedToken:
        issued_at = int(time.time()) if now is None else now
        claims = {
            "iss": self._issuer,
            "aud": self._audience,
            "sub": str(user_id),
            "tid": str(tenant_id),
            "role": role,
            "iat": issued_at,
            "nbf": issued_at,
            "exp": issued_at + self._ttl,
            "jti": uuid.uuid4().hex,
        }
        token = jwt.encode(claims, self._private_key_pem, algorithm=ALGORITHM)
        return IssuedToken(access_token=token, expires_in=self._ttl)


def load_private_key_pem(settings: UserSettings) -> str | None:
    """Return a validated EC P-256 private key PEM, or None if absent/invalid (fail closed)."""
    pem: str | None = None
    if settings.jwt_private_key_pem is not None:
        pem = settings.jwt_private_key_pem.get_secret_value()
    elif settings.jwt_private_key_file and Path(settings.jwt_private_key_file).is_file():
        pem = Path(settings.jwt_private_key_file).read_text(encoding="utf-8")
    if not pem:
        return None
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    except (ValueError, TypeError):
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        return None
    return pem


def public_pem_from_private(private_pem: str) -> str:
    key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
