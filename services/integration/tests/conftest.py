"""Fixtures for Integration Service tests. Keys are generated in memory; time is injected; the real database roles are used.

The Integration, Activity and Challenge apps run in-process against PostgreSQL with their OWN least-privilege roles, so a
test can follow an event from the partner simulator to a Challenge ledger row without any AWS service.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from habitloop_common.clock import FakeClock
from habitloop_common.database import Database
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from hl_activity.main import create_app as create_activity_app
from hl_challenge.main import create_app as create_challenge_app
from hl_integration.lambda_handler import make_handler
from hl_integration.main import create_app as create_integration_app
from hl_integration.normalizer import Processor, WorkerRepository
from hl_integration.relay import build_relay
from hl_integration.simulator import Simulator
from hl_integration.upstream import HabitInfo
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

IB = "/api/integration/v1"
ACT = "/api/activity/v1"
CH = "/api/challenge/v1"
T0 = datetime(
    2026, 12, 5, 10, 0, tzinfo=UTC
)  # Saturday; 11:00 in Berlin; today closes 2026-12-05T23:00Z
MASTER_KEY = "test-master-key-0123456789-abcdefghijklmnop"


@pytest.fixture(scope="session")
def keypair() -> tuple[str, str]:
    return generate_es256_keypair()


@pytest.fixture
def urls() -> dict[str, str]:
    wanted = {
        "migrator": "HL_TEST_MIGRATOR_URL",
        "integration": "HL_TEST_DB_URL_INTEGRATION",
        "worker": "HL_TEST_DB_URL_INTEGRATION_WORKER",
        "relay": "HL_TEST_DB_URL_RELAY",
        "activity": "HL_TEST_DB_URL_ACTIVITY",
        "challenge": "HL_TEST_DB_URL_CHALLENGE",
        "challenge_worker": "HL_TEST_DB_URL_CHALLENGE_WORKER",
        "scheduler": "HL_TEST_DB_URL_SCHEDULER",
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

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class ActivityLookup:
    """The Integration Service's view of Activity: the REAL Activity API called with the caller's token."""

    def __init__(self, activity: TestClient) -> None:
        self._activity = activity
        self.calls = 0
        self.down = False

    def habit(self, token: str, habit_id: uuid.UUID) -> HabitInfo | None:
        from habitloop_common.errors import ProblemError

        self.calls += 1
        if self.down:
            raise ProblemError(503, "Service Unavailable", "down", code="UPSTREAM_UNAVAILABLE")
        r = self._activity.get(
            f"{ACT}/habits/{habit_id}", headers={"Authorization": f"Bearer {token}"}
        )
        if r.status_code == 404:
            return None
        assert r.status_code == 200, r.text
        b = r.json()
        return HabitInfo(
            uuid.UUID(b["id"]), b["unit"], Decimal(str(b["target_value"])), b["status"]
        )


@pytest.fixture
def migrator_engine(urls: dict[str, str]) -> Iterator[Engine]:
    engine = create_engine(urls["migrator"])
    yield engine
    engine.dispose()


@pytest.fixture
def activity(
    monkeypatch: pytest.MonkeyPatch,
    urls: dict[str, str],
    keypair: tuple[str, str],
    clock: FakeClock,
) -> Iterator[TestClient]:
    monkeypatch.setenv("HL_DB_URL", urls["activity"])
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    app = create_activity_app()
    app.state.clock = clock
    app.state.activity_service._clock = clock
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def lookup(activity: TestClient) -> ActivityLookup:
    return ActivityLookup(activity)


@pytest.fixture
def make_integration_app(
    monkeypatch: pytest.MonkeyPatch,
    urls: dict[str, str],
    keypair: tuple[str, str],
    clock: FakeClock,
    lookup: ActivityLookup,
) -> Callable[..., Any]:
    def build(master: str | None = MASTER_KEY) -> Any:
        monkeypatch.setenv("HL_DB_URL", urls["integration"])
        monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
        if master is None:
            monkeypatch.delenv("HL_PARTNER_MASTER_KEY", raising=False)
        else:
            monkeypatch.setenv("HL_PARTNER_MASTER_KEY", master)
        app = create_integration_app()
        app.state.clock = clock
        svc = app.state.integration_service
        svc._clock = clock
        svc._habits = lookup
        return app

    return build


@pytest.fixture
def client(make_integration_app: Callable[..., Any]) -> Iterator[TestClient]:
    with TestClient(make_integration_app(), raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def challenge(
    monkeypatch: pytest.MonkeyPatch,
    urls: dict[str, str],
    keypair: tuple[str, str],
    clock: FakeClock,
    lookup: ActivityLookup,
) -> Iterator[TestClient]:
    from hl_challenge.upstream import HabitInfo as ChHabit

    class ChUpstream:
        def __init__(self) -> None:
            self.aliases: dict[str, str] = {}

        def habit(self, token: str, habit_id: uuid.UUID) -> ChHabit | None:
            r = lookup._activity.get(
                f"{ACT}/habits/{habit_id}", headers={"Authorization": f"Bearer {token}"}
            )
            if r.status_code != 200:
                return None
            b = r.json()
            return ChHabit(uuid.UUID(b["id"]), b["schedule"]["timezone"], b["status"])

        def alias(self, token: str) -> str:
            return self.aliases.get(token, "Tester")

    monkeypatch.setenv("HL_DB_URL", urls["challenge"])
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    app = create_challenge_app()
    app.state.clock = clock
    app.state.challenge_service._clock = clock
    app.state.challenge_service._upstream = ChUpstream()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class World:
    """Helpers that drive the real APIs and run the asynchronous parts on demand."""

    def __init__(
        self,
        keypair: tuple[str, str],
        tenants: list[str],
        client: TestClient,
        activity: TestClient,
        urls: dict[str, str],
        clock: FakeClock,
    ) -> None:
        self._private = keypair[0]
        self.tenants = tenants
        self.client = client
        self.activity = activity
        self.urls = urls
        self.clock = clock
        self._dbs: list[Database] = []

    def person(self, tenant_id: str | None = None, role: str = "MEMBER") -> Person:
        tenant = tenant_id or str(uuid.uuid4())
        if tenant not in self.tenants:
            self.tenants.append(tenant)
        user = str(uuid.uuid4())
        return Person(
            tenant, user, sign_test_token(self._private, user_id=user, tenant_id=tenant, role=role)
        )

    def habit(
        self, who: Person, *, target: str = "30", unit: str = "minutes", tz: str = "Europe/Berlin"
    ) -> str:
        r = self.activity.post(
            f"{ACT}/habits",
            json={"name": "Move", "unit": unit, "target_value": target,
                  "schedule": {"frequency": "DAILY", "window_start": "07:00", "window_end": "21:00", "timezone": tz}},
            headers=who.auth,
        )  # fmt: skip
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def connect(self, who: Person) -> dict[str, Any]:
        r = self.client.post(
            f"{IB}/connections", json={"partner_code": "habitloop-connect"}, headers=who.auth
        )
        assert r.status_code == 201, r.text
        return dict(r.json())

    def mapped(
        self, who: Person, habit_id: str | None = None, **habit: str
    ) -> tuple[dict[str, Any], str]:
        """A connection already associated with a habit; returns (connection incl. secret, habit_id)."""
        habit_id = habit_id or self.habit(who, **habit)
        conn = self.connect(who)
        r = self.client.put(
            f"{IB}/connections/{conn['id']}/habit", json={"habit_id": habit_id}, headers=who.auth
        )
        assert r.status_code == 200, r.text
        return conn, habit_id

    def simulator(self, conn: dict[str, Any]) -> Simulator:
        return Simulator("http://testserver", conn["key_id"], conn["signing_secret"], client=self.client,
                         now=lambda: self.clock.now().timestamp())  # fmt: skip

    def send(
        self,
        conn: dict[str, Any],
        value: float = 30,
        unit: str = "minutes",
        at: datetime | None = None,
        event_id: str | None = None,
    ) -> Any:
        sim = self.simulator(conn)
        return sim.send(
            sim.event(value, unit, occurred_at=at or self.clock.now(), event_id=event_id)
        )

    # ---- asynchronous parts, run on demand ---------------------------------------------------------
    def db(self, role: str, relation: str) -> Database:
        d = Database(self.urls[role], relation)
        self._dbs.append(d)
        return d

    def processor(self, **kw: Any) -> Processor:
        return Processor(
            WorkerRepository(self.db("worker", "integration.raw_events")),
            self.clock,
            max_attempts=3,
            **kw,
        )

    def integration_relay(self, processor: Processor | None = None, **kw: Any) -> Any:
        handler = make_handler(processor or self.processor())
        return build_relay(
            self.db("relay", "integration.raw_events"), handler, self.clock, max_attempts=3, **kw
        )

    def activity_relay(self, **kw: Any) -> Any:
        from habitloop_common.eventbus import PostgresInboxTransport
        from hl_activity.relay import Relay

        db = self.db("relay", "activity.habits")
        transport = PostgresInboxTransport(db, "challenge.enqueue_event", self.clock)
        return Relay(
            db,
            transport,
            self.clock,
            max_attempts=3,
            on_watermark=lambda w: transport.record_watermark("activity", w),
            **kw,
        )

    def challenge_worker(self) -> Any:
        from hl_challenge.worker import Worker

        return Worker(
            self.db("challenge_worker", "challenge.challenges"), self.clock, max_attempts=3
        )

    def dispose(self) -> None:
        for d in self._dbs:
            d.dispose()


@pytest.fixture
def world(
    keypair: tuple[str, str],
    client: TestClient,
    activity: TestClient,
    urls: dict[str, str],
    clock: FakeClock,
    migrator_engine: Engine,
) -> Iterator[World]:
    tenants: list[str] = []
    w = World(keypair, tenants, client, activity, urls, clock)
    yield w
    w.dispose()
    if tenants:
        purge(migrator_engine, tenants)


def purge(engine: Engine, tenants: list[str]) -> None:
    t = {"t": tenants}
    with engine.begin() as conn:
        for sql in (
            "DELETE FROM challenge.processed_events WHERE event_id IN (SELECT event_id FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[])))",
            "DELETE FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM challenge.participations WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM challenge.challenges WHERE owner_tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM challenge.communities WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM challenge.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM integration.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM integration.raw_events WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM integration.connections WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
        ):
            conn.execute(text(sql), t)
        conn.execute(text("DELETE FROM challenge.source_watermarks"))


@pytest.fixture
def rows(migrator_engine: Engine) -> Callable[..., list[dict[str, Any]]]:
    """Read rows as the migrator (owner) for evidence in assertions; tests never use this to write."""

    def run(sql: str, **params: Any) -> list[dict[str, Any]]:
        with migrator_engine.connect() as conn:
            return [dict(r) for r in conn.execute(text(sql), params).mappings()]

    return run
