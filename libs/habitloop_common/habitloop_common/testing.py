"""Reusable smoke-test suite for the six services (import into each service's tests)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .guard import LocalSafetyError

DEAD_DB_URL = "postgresql+psycopg://nobody:nobody@127.0.0.1:1/none"  # nothing listens on port 1


class StandardServiceSmoke:
    """Subclass and set ``slug``, ``create_app``, ``uses_database`` / ``uses_dynamodb``."""

    slug: ClassVar[str]
    create_app: ClassVar[Callable[[], FastAPI]]
    uses_database: ClassVar[bool] = True
    uses_dynamodb: ClassVar[bool] = False

    def _client(self) -> TestClient:
        return TestClient(type(self).create_app(), raise_server_exceptions=False)

    # --- always-on tests -------------------------------------------------------------------
    def test_liveness_ok(self) -> None:
        r = self._client().get(f"/api/{self.slug}/health/live")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"
        assert r.json()["service"] == self.slug

    def test_not_ready_without_dependency_configuration(self) -> None:
        r = self._client().get(f"/api/{self.slug}/health/ready")
        assert r.status_code == 503
        body = r.json()
        assert body["status"] == "not_ready"
        assert "unavailable" in body["checks"].values()

    def test_not_ready_when_dependency_unreachable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        if self.uses_database:
            monkeypatch.setenv("HL_DB_URL", DEAD_DB_URL)
        if self.uses_dynamodb:
            monkeypatch.setenv("HL_DYNAMODB_ENDPOINT", "http://127.0.0.1:1")
        r = self._client().get(f"/api/{self.slug}/health/ready")
        assert r.status_code == 503
        assert r.json()["status"] == "not_ready"

    def test_unknown_route_returns_problem_json_with_correlation_id(self) -> None:
        r = self._client().get(
            f"/api/{self.slug}/nope", headers={"X-Correlation-ID": "abc12345-xyz"}
        )
        assert r.status_code == 404
        assert r.headers["content-type"].startswith("application/problem+json")
        assert r.json()["correlation_id"] == "abc12345-xyz"
        assert r.headers["X-Correlation-ID"] == "abc12345-xyz"

    def test_invalid_correlation_id_is_replaced(self) -> None:
        r = self._client().get(
            f"/api/{self.slug}/health/live", headers={"X-Correlation-ID": "bad id with spaces"}
        )
        assert r.headers["X-Correlation-ID"] != "bad id with spaces"
        assert len(r.headers["X-Correlation-ID"]) >= 8

    def test_openapi_metadata(self) -> None:
        r = self._client().get(f"/api/{self.slug}/openapi.json")
        assert r.status_code == 200
        spec: dict[str, Any] = r.json()
        assert spec["info"]["title"].startswith("HabitLoop")
        assert f"/api/{self.slug}/health/ready" in spec["paths"]

    def test_guard_refuses_real_aws_profile(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AWS_PROFILE", "some-real-profile")
        with pytest.raises(LocalSafetyError):
            type(self).create_app()

    # --- integration (needs the local emulators; see scripts/dev) --------------------------
    def extra_live_env(self) -> dict[str, str]:
        """Override to supply additional configuration a service needs to report ready."""
        return {}

    @pytest.fixture
    def live_dependency(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        import os

        for name, value in self.extra_live_env().items():
            monkeypatch.setenv(name, value)

        if self.uses_database:
            url = os.environ.get("HL_TEST_DB_URL_" + self.slug.upper())
            if not url:
                pytest.skip("HL_TEST_DB_URL_<SERVICE> not set (start PostgreSQL first)")
            monkeypatch.setenv("HL_DB_URL", url)
            yield
        else:
            from moto.server import ThreadedMotoServer

            server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
            server.start()
            _, port = server.get_host_and_port()
            monkeypatch.setenv("HL_DYNAMODB_ENDPOINT", f"http://127.0.0.1:{port}")
            try:
                yield
            finally:
                server.stop()

    @pytest.mark.integration
    def test_ready_with_live_dependency(self, live_dependency: None) -> None:
        r = self._client().get(f"/api/{self.slug}/health/ready")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "ready"


# ---- authentication test helpers (reusable by every service's tests) --------------------------


def generate_es256_keypair() -> tuple[str, str]:
    """Ephemeral, in-memory test signing material (private PEM, public PEM). Never persisted."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    return private, public


def sign_test_token(
    private_pem: str,
    *,
    user_id: str | None = None,
    tenant_id: str | None = None,
    role: str = "MEMBER",
    issuer: str = "habitloop-user",
    audience: str = "habitloop-api",
    ttl: int = 900,
    now: int | None = None,
    **overrides: Any,
) -> str:
    """Sign a token with the real claim layout; ``overrides`` replace or (None) remove claims."""
    import time
    import uuid

    import jwt

    issued = int(time.time()) if now is None else now
    claims: dict[str, Any] = {
        "iss": issuer,
        "aud": audience,
        "sub": user_id or str(uuid.uuid4()),
        "tid": tenant_id or str(uuid.uuid4()),
        "role": role,
        "iat": issued,
        "nbf": issued,
        "exp": issued + ttl,
        "jti": uuid.uuid4().hex,
    }
    for key, value in overrides.items():
        if value is None:
            claims.pop(key, None)
        else:
            claims[key] = value
    return jwt.encode(claims, private_pem, algorithm="ES256")


# ---- synthetic Activity occurrence events (the shape of contracts/events/activity.occurrence.*.v1)
# ----
def make_event(
    tenant_id: str,
    user_id: str,
    habit_id: str,
    occurrence_id: str | None = None,
    *,
    kind: str = "completed",
    version: int = 2,
    local_date: str = "2026-12-06",
    completed_at: str | None = "2026-12-06T09:00:00+00:00",
    occurred_at: str | None = None,
    event_id: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    state = status or ("MISSED" if kind == "missed" else "DONE")
    return {
        "event_id": event_id or str(uuid.uuid4()),
        "type": f"activity.occurrence.{kind}",
        "version": 1,
        "tenant_id": tenant_id,
        "correlation_id": "test-corr",
        "occurred_at": occurred_at or completed_at or "2026-12-06T09:00:00+00:00",
        "data": {
            "occurrence_id": occurrence_id or str(uuid.uuid4()),
            "habit_id": habit_id,
            "user_id": user_id,
            "local_date": local_date,
            "status": state,
            "previous_status": "MISSED" if kind == "corrected" else "OPEN",
            "progress_value": "1.000",
            "target_value": "1.000",
            "state_version": version,
            "completed_at": completed_at if state == "DONE" else None,
            "closes_at": "2026-12-06T23:00:00+00:00",
            "late": kind == "corrected",
            "cause": "MANUAL_LOG" if state == "DONE" else "AUTO_CLOSED",
        },
    }
