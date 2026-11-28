"""Fixtures for Activity Service tests. All key material is generated in memory; time is injected."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from habitloop_common.clock import FakeClock
from habitloop_common.metrics import RecordingMetrics
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from hl_activity.main import create_app
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

BASE = "/api/activity/v1"
# Saturday 5 Dec 2026, 11:00 in Berlin. Today's Berlin occurrence closes 2026-12-05T23:00Z and its
# 24-hour correction window ends 2026-12-06T23:00Z.
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)


@pytest.fixture(scope="session")
def keypair() -> tuple[str, str]:
    return generate_es256_keypair()


@pytest.fixture
def db_urls() -> tuple[str, str]:
    migrator = os.environ.get("HL_TEST_MIGRATOR_URL")
    runtime = os.environ.get("HL_TEST_DB_URL_ACTIVITY")
    if not (migrator and runtime):
        pytest.skip("local PostgreSQL URLs not provided (run scripts/dev/test.ps1 -Integration)")
    return migrator, runtime


@pytest.fixture
def scheduler_url() -> str:
    """The maintenance job's own role (cross-tenant functions are NOT executable by the API role)."""
    url = os.environ.get("HL_TEST_DB_URL_SCHEDULER")
    if not url:
        pytest.skip("scheduler role URL not provided (run scripts/dev/test.ps1 -Integration)")
    return url


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@pytest.fixture
def app(
    monkeypatch: pytest.MonkeyPatch,
    db_urls: tuple[str, str],
    keypair: tuple[str, str],
    clock: FakeClock,
) -> Any:
    monkeypatch.setenv("HL_DB_URL", db_urls[1])
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])  # verification material only
    application = create_app()
    application.state.clock = clock
    application.state.activity_service._clock = clock
    return application


@pytest.fixture
def metrics(app: Any) -> RecordingMetrics:
    recorder = RecordingMetrics()
    app.state.metrics = recorder
    app.state.activity_service._metrics = recorder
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


@dataclass
class Person:
    tenant_id: str
    user_id: str
    token: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class Api:
    """Helper that creates identities (signed with the in-memory test key) and calls the API."""

    def __init__(self, client: TestClient, private_pem: str, tenants: list[str]) -> None:
        self.client = client
        self._private = private_pem
        self._tenants = tenants
        self._counter = 0

    def person(self, tenant_id: str | None = None, role: str = "MEMBER") -> Person:
        tenant = tenant_id or str(uuid.uuid4())
        if tenant not in self._tenants:
            self._tenants.append(tenant)
        user = str(uuid.uuid4())
        return Person(
            tenant, user, sign_test_token(self._private, user_id=user, tenant_id=tenant, role=role)
        )

    @staticmethod
    def schedule(**over: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "frequency": "DAILY",
            "window_start": "07:00",
            "window_end": "21:00",
            "timezone": "Europe/Berlin",
        }
        body.update(over)
        return body

    def create_habit(self, who: Person, **over: Any) -> dict[str, Any]:
        schedule = over.pop("schedule", None) or self.schedule()
        body = {"name": "Habit " + uuid.uuid4().hex[:6], "schedule": schedule, **over}
        r = self.client.post(f"{BASE}/habits", json=body, headers=who.auth)
        assert r.status_code == 201, r.text
        return dict(r.json())

    def occurrences(
        self, who: Person, habit_id: str, start: str | None = None, end: str | None = None
    ) -> list[dict[str, Any]]:
        params = {k: v for k, v in (("from", start), ("to", end)) if v}
        r = self.client.get(
            f"{BASE}/habits/{habit_id}/occurrences", params=params, headers=who.auth
        )
        assert r.status_code == 200, r.text
        return list(r.json())

    def occurrence_on(self, who: Person, habit_id: str, local_date: str) -> dict[str, Any]:
        rows = self.occurrences(who, habit_id, local_date, local_date)
        assert len(rows) == 1, rows
        return rows[0]

    def log(self, who: Person, habit_id: str, key: str | None = None, **body: Any) -> Any:
        headers = {**who.auth, "Idempotency-Key": key or uuid.uuid4().hex}
        return self.client.post(f"{BASE}/habits/{habit_id}/logs", json=body, headers=headers)


@pytest.fixture
def api(client: TestClient, keypair: tuple[str, str], migrator_engine: Engine) -> Iterator[Api]:
    tenants: list[str] = []
    yield Api(client, keypair[0], tenants)
    if tenants:  # remove only what this test created (cascades to versions, occurrences, logs)
        with migrator_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
                {"t": tenants},
            )
            conn.execute(
                text("DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
                {"t": tenants},
            )


@pytest.fixture
def outbox(migrator_engine: Engine) -> Any:
    """Reader of committed outbox rows (as the migration owner, since the runtime role cannot)."""

    def read(tenant_id: str, event_type: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM activity.outbox WHERE tenant_id = :t"
        params: dict[str, Any] = {"t": tenant_id}
        if event_type:
            sql += " AND event_type = :e"
            params["e"] = event_type
        with migrator_engine.connect() as conn:
            return [dict(r) for r in conn.execute(text(sql + " ORDER BY id"), params).mappings()]

    return read
