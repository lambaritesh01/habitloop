"""Fixtures for User Service tests. Everything secret here is generated at run time and in memory."""

from __future__ import annotations

import os
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from habitloop_common.metrics import RecordingMetrics
from habitloop_common.testing import generate_es256_keypair
from hl_user.main import create_app
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


@pytest.fixture(scope="session")
def keypair() -> tuple[str, str]:
    return generate_es256_keypair()


@pytest.fixture
def db_urls() -> tuple[str, str]:
    """(migrator URL, svc_user URL) of the local PostgreSQL; skip if it is not running."""
    migrator = os.environ.get("HL_TEST_MIGRATOR_URL")
    runtime = os.environ.get("HL_TEST_DB_URL_USER")
    if not (migrator and runtime):
        pytest.skip("local PostgreSQL URLs not provided (run scripts/dev/test.ps1 -Integration)")
    return migrator, runtime


@pytest.fixture
def fast_hashing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cheap Argon2 parameters so the suite stays fast (production defaults are much higher)."""
    monkeypatch.setenv("HL_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("HL_ARGON2_MEMORY_COST_KIB", "8192")
    monkeypatch.setenv("HL_ARGON2_PARALLELISM", "1")


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch,
    db_urls: tuple[str, str],
    keypair: tuple[str, str],
    fast_hashing_env: None,
) -> Any:
    monkeypatch.setenv("HL_DB_URL", db_urls[1])
    monkeypatch.setenv("HL_JWT_PRIVATE_KEY_PEM", keypair[0])
    return create_app()


@pytest.fixture
def metrics(app: Any) -> RecordingMetrics:
    recorder = RecordingMetrics()
    app.state.metrics = recorder
    app.state.user_service._metrics = recorder
    return recorder


@pytest.fixture
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def migrator_engine(db_urls: tuple[str, str]) -> Iterator[Engine]:
    engine = create_engine(db_urls[0])
    yield engine
    engine.dispose()


@pytest.fixture
def svc_engine(db_urls: tuple[str, str]) -> Iterator[Engine]:
    engine = create_engine(db_urls[1])
    yield engine
    engine.dispose()


@pytest.fixture
def strong_password() -> str:
    return "Pw-" + secrets.token_urlsafe(18)


@dataclass
class Account:
    email: str
    password: str
    user_id: str
    tenant_id: str
    role: str
    token: str = ""

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class Api:
    """Thin helper around the running app; records tenants so the fixture can delete them."""

    def __init__(self, client: TestClient, password: str, created: list[str]) -> None:
        self.client = client
        self.password = password
        self._created = created

    @staticmethod
    def email() -> str:
        return f"t{uuid.uuid4().hex[:12]}@example.test"

    def payload(
        self, tenant: dict[str, str], email: str | None = None, **over: Any
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "email": email or self.email(),
            "password": self.password,
            "display_name": "Test " + uuid.uuid4().hex[:6],
            "timezone": "Europe/Berlin",
            "tenant": tenant,
        }
        body.update(over)
        return body

    def _account(self, response_json: dict[str, Any], password: str) -> Account:
        user, tenant = response_json["user"], response_json["tenant"]
        if tenant["id"] not in self._created:
            self._created.append(tenant["id"])
        return Account(user["email"], password, user["id"], tenant["id"], user["role"])

    def login(self, account: Account) -> Account:
        r = self.client.post(
            "/api/user/v1/auth/login", json={"email": account.email, "password": account.password}
        )
        assert r.status_code == 200, r.text
        account.token = r.json()["access_token"]
        return account

    def register_admin(self, tenant_name: str | None = None) -> Account:
        name = tenant_name or ("Tenant " + uuid.uuid4().hex[:8])
        r = self.client.post(
            "/api/user/v1/auth/register", json=self.payload({"mode": "create", "name": name})
        )
        assert r.status_code == 201, r.text
        return self.login(self._account(r.json(), self.password))

    def invite(self, admin: Account) -> str:
        r = self.client.post("/api/user/v1/tenants/me/invites", headers=admin.auth)
        assert r.status_code == 201, r.text
        return str(r.json()["token"])

    def register_member(self, token: str) -> Account:
        r = self.client.post(
            "/api/user/v1/auth/register", json=self.payload({"mode": "join", "invite_token": token})
        )
        assert r.status_code == 201, r.text
        return self.login(self._account(r.json(), self.password))


@pytest.fixture
def api(client: TestClient, strong_password: str, migrator_engine: Engine) -> Iterator[Api]:
    created: list[str] = []
    yield Api(client, strong_password, created)
    if created:  # delete only the tenants this test created (cascades to users and invitations)
        with migrator_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM users.tenants WHERE id = ANY(CAST(:ids AS uuid[]))"),
                {"ids": created},
            )
