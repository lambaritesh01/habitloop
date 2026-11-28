"""Fixtures for Challenge Service tests. Keys are generated in memory; time is injected."""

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
from habitloop_common.database import Database
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from hl_challenge.main import create_app
from hl_challenge.upstream import HabitInfo
from hl_challenge.worker import Worker
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

BASE = "/api/challenge/v1"
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)  # Saturday; 11:00 in Berlin


@pytest.fixture(scope="session")
def keypair() -> tuple[str, str]:
    return generate_es256_keypair()


@pytest.fixture
def urls() -> dict[str, str]:
    wanted = {
        "migrator": "HL_TEST_MIGRATOR_URL",
        "challenge": "HL_TEST_DB_URL_CHALLENGE",
        "worker": "HL_TEST_DB_URL_CHALLENGE_WORKER",
        "relay": "HL_TEST_DB_URL_RELAY",
        "activity": "HL_TEST_DB_URL_ACTIVITY",
    }
    found = {k: os.environ.get(v) for k, v in wanted.items()}
    if not all(found.values()):
        pytest.skip("local PostgreSQL URLs not provided (run scripts/dev/test.ps1 -Integration)")
    return {k: str(v) for k, v in found.items()}


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(T0)


@dataclass
class Person:
    tenant_id: str
    user_id: str
    token: str
    alias: str

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class FakeUpstream:
    """Stands in for Activity and User: habits are registered per caller token (ownership by construction)."""

    def __init__(self) -> None:
        self.habits: dict[tuple[str, uuid.UUID], HabitInfo] = {}
        self.aliases: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []
        self.down = False

    def add(self, who: Person, *, tz: str = "Europe/Berlin", status: str = "ACTIVE") -> str:
        habit_id = uuid.uuid4()
        self.habits[(who.token, habit_id)] = HabitInfo(habit_id, tz, status)
        self.aliases[who.token] = who.alias
        return str(habit_id)

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        from habitloop_common.errors import ProblemError

        self.calls.append(("habit", token))
        if self.down:
            raise ProblemError(503, "Service Unavailable", "down", code="UPSTREAM_UNAVAILABLE")
        return self.habits.get((token, habit_id))

    def alias(self, token: str) -> str:
        self.calls.append(("alias", token))
        return self.aliases[token]


@pytest.fixture
def fake_upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def make_app(
    monkeypatch: pytest.MonkeyPatch,
    urls: dict[str, str],
    keypair: tuple[str, str],
    clock: FakeClock,
) -> Any:
    def build(upstream: Any) -> Any:
        monkeypatch.setenv("HL_DB_URL", urls["challenge"])
        monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])  # verification material only
        application = create_app()
        application.state.clock = clock
        service = application.state.challenge_service
        service._clock = clock
        service._upstream = upstream
        return application

    return build


@pytest.fixture
def app(make_app: Any, fake_upstream: FakeUpstream) -> Any:
    return make_app(fake_upstream)


@pytest.fixture
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def migrator_engine(urls: dict[str, str]) -> Iterator[Engine]:
    engine = create_engine(urls["migrator"])
    yield engine
    engine.dispose()


@pytest.fixture
def svc_engine(urls: dict[str, str]) -> Iterator[Engine]:
    engine = create_engine(urls["challenge"])
    yield engine
    engine.dispose()


def purge(engine: Engine, tenants: list[str]) -> None:
    with engine.begin() as conn:
        t = {"t": tenants}
        conn.execute(
            text(
                "DELETE FROM challenge.processed_events WHERE event_id IN (SELECT event_id FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[])))"
            ),
            t,
        )
        conn.execute(
            text("DELETE FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
        )
        conn.execute(
            text("DELETE FROM challenge.participations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
            t,
        )
        conn.execute(
            text(
                "DELETE FROM challenge.challenges WHERE owner_tenant_id = ANY(CAST(:t AS uuid[]))"
            ),
            t,
        )
        conn.execute(
            text("DELETE FROM challenge.communities WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
        )
        conn.execute(
            text("DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
        )
        conn.execute(
            text("DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
        )


class Api:
    def __init__(
        self, client: TestClient, private_pem: str, tenants: list[str], upstream: FakeUpstream
    ) -> None:
        self.client = client
        self._private = private_pem
        self._tenants = tenants
        self.upstream = upstream
        self._n = 0

    def person(
        self, tenant_id: str | None = None, role: str = "MEMBER", alias: str | None = None
    ) -> Person:
        tenant = tenant_id or str(uuid.uuid4())
        if tenant not in self._tenants:
            self._tenants.append(tenant)
        user = str(uuid.uuid4())
        self._n += 1
        token = sign_test_token(self._private, user_id=user, tenant_id=tenant, role=role)
        return Person(tenant, user, token, alias or f"Person{self._n}")

    def challenge(self, who: Person, **over: Any) -> dict[str, Any]:
        body = {
            "name": "Challenge " + uuid.uuid4().hex[:6],
            "visibility": "PUBLIC",
            "target_value": 3,
            "starts_on": "2026-12-05",
            "ends_on": "2026-12-15",
            **over,
        }
        r = self.client.post(f"{BASE}/challenges", json=body, headers=who.auth)
        assert r.status_code == 201, r.text
        return dict(r.json())

    def join(self, who: Person, challenge_id: str, habit_id: str | None = None) -> Any:
        habit_id = habit_id or self.upstream.add(who)
        return self.client.post(
            f"{BASE}/challenges/{challenge_id}/join", json={"habit_id": habit_id}, headers=who.auth
        )

    def joined(self, who: Person, challenge_id: str) -> tuple[dict[str, Any], str]:
        habit_id = self.upstream.add(who)
        r = self.join(who, challenge_id, habit_id)
        assert r.status_code == 201, r.text
        return dict(r.json()), habit_id


@pytest.fixture
def api(
    client: TestClient,
    keypair: tuple[str, str],
    migrator_engine: Engine,
    fake_upstream: FakeUpstream,
) -> Iterator[Api]:
    tenants: list[str] = []
    yield Api(client, keypair[0], tenants, fake_upstream)
    if tenants:
        purge(migrator_engine, tenants)


@pytest.fixture
def worker(urls: dict[str, str], clock: FakeClock) -> Iterator[Worker]:
    db = Database(urls["worker"], "challenge.challenges")
    yield Worker(db, clock, max_attempts=3)
    db.dispose()


@pytest.fixture
def watermark(urls: dict[str, str], clock: FakeClock, migrator_engine: Engine) -> Iterator[Any]:
    """Report an Activity delivery watermark as the relay role does (monotone). The shared single-row table is
    reset around each test because a monotone value left behind by one test would leak into the next."""
    engine = create_engine(urls["relay"])
    with migrator_engine.begin() as conn:
        conn.execute(text("DELETE FROM challenge.source_watermarks"))

    def run(at: datetime) -> datetime:
        with engine.begin() as conn:
            return conn.execute(
                text("SELECT challenge.record_watermark('activity', :w, :now)"),
                {"w": at, "now": clock.now()},
            ).scalar_one()

    yield run
    engine.dispose()
    with migrator_engine.begin() as conn:
        conn.execute(text("DELETE FROM challenge.source_watermarks"))


@pytest.fixture
def enqueue(urls: dict[str, str], clock: FakeClock) -> Iterator[Any]:
    """Deliver an envelope to the local inbox as the relay role would."""
    import json

    engine = create_engine(urls["relay"])

    def run(envelope: dict[str, Any]) -> str:
        with engine.begin() as conn:
            return str(
                conn.execute(
                    text("SELECT challenge.enqueue_event(CAST(:e AS jsonb), :now)"),
                    {"e": json.dumps(envelope), "now": clock.now()},
                ).scalar_one()
            )

    yield run
    engine.dispose()


@pytest.fixture
def ledger(migrator_engine: Engine) -> Any:
    def read(participation_id: str) -> list[dict[str, Any]]:
        with migrator_engine.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT * FROM challenge.progress_ledger WHERE participation_id = :p ORDER BY local_date, occurrence_id"
                    ),
                    {"p": participation_id},
                ).mappings()
            ]

    return read


@pytest.fixture
def participation(migrator_engine: Engine) -> Any:
    def read(participation_id: str) -> dict[str, Any]:
        with migrator_engine.connect() as conn:
            return dict(
                conn.execute(
                    text("SELECT * FROM challenge.participations WHERE id = :p"),
                    {"p": participation_id},
                )
                .mappings()
                .one()
            )

    return read
