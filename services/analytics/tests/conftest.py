"""Fixtures for Analytics tests: an in-process DynamoDB/SQS emulator (moto), an injected clock, and event builders.

The primary persistence tests run real boto3 SDK operations against an explicit loopback emulator endpoint (never a Python dict).
Every test gets its own table, so tests cannot see each other's items.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from habitloop_common.clock import FakeClock
from habitloop_common.metrics import RecordingMetrics
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from hl_analytics.aws import dynamodb_client, sqs_client
from hl_analytics.main import create_app
from hl_analytics.projector import Projector
from hl_analytics.service import AnalyticsService
from hl_analytics.store import Store
from hl_analytics.testkit import NOW, Ids


@pytest.fixture(scope="session")
def moto_endpoint() -> Iterator[str]:
    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    _, port = server.get_host_and_port()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.stop()


@pytest.fixture(scope="session")
def keypair() -> tuple[str, str]:
    return generate_es256_keypair()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


class RecordingClient:
    """Wraps the boto3 DynamoDB client and records every operation name (proves: no Scan, only keyed access)."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if callable(attr) and not name.startswith("_"):

            def wrapper(*args: Any, **kwargs: Any) -> Any:
                self.calls.append(name)
                return attr(*args, **kwargs)

            return wrapper
        return attr


@pytest.fixture
def table_name() -> str:
    return "analytics-" + uuid.uuid4().hex[:12]


@pytest.fixture
def ddb(moto_endpoint: str) -> RecordingClient:
    return RecordingClient(dynamodb_client(moto_endpoint))


@pytest.fixture
def store(ddb: RecordingClient, table_name: str) -> Store:
    s = Store(ddb, table_name)
    s.ensure_table()
    return s


@pytest.fixture
def metrics() -> RecordingMetrics:
    return RecordingMetrics()


@pytest.fixture
def projector(store: Store, clock: FakeClock, metrics: RecordingMetrics) -> Projector:
    return Projector(store, clock, metrics)


@pytest.fixture
def sqs(moto_endpoint: str) -> Any:
    return sqs_client(moto_endpoint)


@pytest.fixture
def ids() -> Ids:
    return Ids()


@pytest.fixture
def app_client(monkeypatch: pytest.MonkeyPatch, moto_endpoint: str, keypair: tuple[str, str], store: Store, clock: FakeClock,
               metrics: RecordingMetrics, projector: Projector, table_name: str) -> Iterator[TestClient]:  # fmt: skip
    monkeypatch.setenv("HL_DYNAMODB_ENDPOINT", moto_endpoint)
    monkeypatch.setenv("HL_DYNAMODB_TABLE", table_name)
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    app = create_app()
    app.state.analytics_service = AnalyticsService(
        store, clock, metrics, projector, min_cohort_size=3
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


class Tokens:
    def __init__(self, private_pem: str) -> None:
        self._private = private_pem

    def header(self, tenant: str, user: str, role: str = "MEMBER") -> dict[str, str]:
        return {
            "Authorization": "Bearer "
            + sign_test_token(self._private, user_id=user, tenant_id=tenant, role=role)
        }


@pytest.fixture
def tokens(keypair: tuple[str, str]) -> Tokens:
    return Tokens(keypair[0])


# ---- the real services, in-process, against the real PostgreSQL roles and the DynamoDB/SQS emulator ----------------------------------
@dataclass
class Person:
    tenant_id: str
    user_id: str
    auth: dict[str, str]


class World:
    """Drives the REAL Activity, Challenge and Integration apps and runs every asynchronous stage on demand:
    Integration relay + Lambda handler -> Activity outbox -> fan-out relay (Challenge inbox + analytics queue) -> Challenge worker
    -> Challenge outbox -> relay (file + analytics queue) -> analytics consumer -> DynamoDB."""

    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)
        self._dbs: list[Any] = []
        self._cache: dict[tuple[str, str], Any] = {}
        self.tenants: list[str] = []

    def person(self, tenant: str | None = None, role: str = "MEMBER") -> Person:
        tenant = tenant or str(uuid.uuid4())
        if tenant not in self.tenants:
            self.tenants.append(tenant)
        user = str(uuid.uuid4())
        return Person(tenant, user, self.tokens.header(tenant, user, role))

    def habit(
        self, who: Person, *, target: str = "1", unit: str = "times", tz: str = "Europe/Berlin"
    ) -> str:
        r = self.activity.post(
            "/api/activity/v1/habits",
            json={"name": "Move", "unit": unit, "target_value": target,
                  "schedule": {"frequency": "DAILY", "window_start": "07:00", "window_end": "21:00", "timezone": tz}},
            headers=who.auth,
        )  # fmt: skip
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def log(
        self,
        who: Person,
        habit: str,
        *,
        logged_at: datetime | None = None,
        value: str | None = None,
    ) -> Any:
        body: dict[str, Any] = {}
        if logged_at:
            body["logged_at"] = logged_at.isoformat()
        if value:
            body["value"] = value
        return self.activity.post(
            f"/api/activity/v1/habits/{habit}/logs", json=body,
            headers={**who.auth, "Idempotency-Key": uuid.uuid4().hex, "X-Correlation-ID": "corr-e2e-analytics"},
        )  # fmt: skip

    def at(self, year: int, month: int, day: int, hour: int = 10, minute: int = 0) -> datetime:
        moment = datetime(year, month, day, hour, minute, tzinfo=UTC)
        self.clock.set(moment)
        return moment

    # ---- challenge helpers ---------------------------------------------------------------------------------------------------------
    def challenge(self, owner: Person, **over: Any) -> str:
        body = {"name": "Run " + uuid.uuid4().hex[:6], "visibility": "PUBLIC", "target_value": 5, "starts_on": "2026-12-01",
                "ends_on": "2026-12-20", **over}  # fmt: skip
        r = self.challenge_api.post("/api/challenge/v1/challenges", json=body, headers=owner.auth)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def join(self, who: Person, challenge: str, habit: str) -> str:
        r = self.challenge_api.post(
            f"/api/challenge/v1/challenges/{challenge}/join",
            json={"habit_id": habit},
            headers=who.auth,
        )
        assert r.status_code == 201, r.text
        return str(r.json()["participation_id"])

    def challenge_progress(self, who: Person, challenge: str) -> dict[str, Any]:
        return dict(
            self.challenge_api.get(
                f"/api/challenge/v1/challenges/{challenge}/progress", headers=who.auth
            ).json()
        )

    # ---- asynchronous stages ---------------------------------------------------------------------------------------------------------
    def db(self, role: str, relation: str) -> Any:
        from habitloop_common.database import Database

        key = (role, relation)
        if (
            key not in self._cache
        ):  # one small pool per role: tests must not exhaust the server's connection slots
            self._cache[key] = Database(self.urls[role], relation, pool_size=2, max_overflow=1)
            self._dbs.append(self._cache[key])
        return self._cache[key]

    def close_days(self) -> int:
        from hl_activity.maintenance import close_overdue

        return close_overdue(self.db("scheduler", "activity.habits"), self.clock)

    def flush(self, rounds: int = 3) -> None:
        """Run every stage to quiescence (several rounds because each stage feeds the next)."""
        from habitloop_common.eventbus import FileTransport, PostgresInboxTransport
        from habitloop_common.outbox_relay import OutboxRelay
        from habitloop_common.sqs import FanOutTransport, SqsTransport
        from hl_activity.relay import Relay
        from hl_analytics.consumer import Consumer
        from hl_challenge.worker import Worker
        from hl_integration.lambda_handler import make_handler
        from hl_integration.normalizer import Processor, WorkerRepository
        from hl_integration.relay import build_relay

        relay_db = self.db("relay", "activity.habits")
        inbox = PostgresInboxTransport(relay_db, "challenge.enqueue_event", self.clock)
        for _ in range(rounds):
            handler = make_handler(
                Processor(
                    WorkerRepository(self.db("integration_worker", "integration.raw_events")),
                    self.clock,
                )
            )
            build_relay(self.db("relay", "integration.raw_events"), handler, self.clock).drain()
            fan = FanOutTransport([inbox, SqsTransport(self.sqs, self.queue)])
            Relay(
                relay_db,
                fan,
                self.clock,
                on_watermark=lambda w: inbox.record_watermark("activity", w),
            ).drain()
            Worker(self.db("challenge_worker", "challenge.challenges"), self.clock).run_once()
            sink = FanOutTransport(
                [FileTransport(self.events_file), SqsTransport(self.sqs, self.queue)]
            )
            OutboxRelay(
                self.db("relay", "challenge.challenges"), "challenge", sink, self.clock
            ).drain()
            Consumer(self.sqs, self.queue, self.projector, self.metrics, dlq_url=self.dlq).drain()

    def api(self, who: Person, path: str) -> Any:
        return self.analytics.get(f"/api/analytics/v1{path}", headers=who.auth)

    def dispose(self) -> None:
        for d in self._dbs:
            d.dispose()


@pytest.fixture
def urls() -> dict[str, str]:
    wanted = {
        "migrator": "HL_TEST_MIGRATOR_URL", "activity": "HL_TEST_DB_URL_ACTIVITY", "challenge": "HL_TEST_DB_URL_CHALLENGE",
        "integration": "HL_TEST_DB_URL_INTEGRATION", "relay": "HL_TEST_DB_URL_RELAY", "scheduler": "HL_TEST_DB_URL_SCHEDULER",
        "challenge_worker": "HL_TEST_DB_URL_CHALLENGE_WORKER", "integration_worker": "HL_TEST_DB_URL_INTEGRATION_WORKER",
        "operator": "HL_TEST_DB_URL_ANALYTICS_OPERATOR",
    }  # fmt: skip
    found = {k: os.environ.get(v) for k, v in wanted.items()}
    if not all(found.values()):
        pytest.skip("local PostgreSQL URLs not provided (run scripts/dev/test.ps1 -Integration)")
    return {k: str(v) for k, v in found.items()}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, urls: dict[str, str], keypair: tuple[str, str], clock: FakeClock, tokens: Any, store: Store,
          projector: Projector, metrics: RecordingMetrics, sqs: Any, app_client: TestClient, tmp_path: Path) -> Iterator[World]:  # fmt: skip
    from hl_activity.main import create_app as activity_app
    from hl_challenge.main import create_app as challenge_app
    from hl_challenge.upstream import HabitInfo as ChHabit
    from hl_integration.main import create_app as integration_app
    from hl_integration.upstream import HabitInfo
    from sqlalchemy import create_engine, text

    queue = sqs.create_queue(
        QueueName="e2e-" + uuid.uuid4().hex[:10], Attributes={"VisibilityTimeout": "0"}
    )["QueueUrl"]
    dlq = sqs.create_queue(QueueName="e2e-dlq-" + uuid.uuid4().hex[:10])["QueueUrl"]
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    monkeypatch.setenv("HL_PARTNER_MASTER_KEY", "test-master-key-0123456789-abcdefghijklmnop")
    monkeypatch.setenv("HL_DB_URL", urls["activity"])
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    monkeypatch.setenv("HL_DB_URL", urls["challenge"])
    chl = challenge_app()
    chl.state.clock = clock
    chl.state.challenge_service._clock = clock
    monkeypatch.setenv("HL_DB_URL", urls["integration"])
    ig = integration_app()
    ig.state.clock = clock
    ig.state.integration_service._clock = clock
    with (
        TestClient(act, raise_server_exceptions=False) as ac,
        TestClient(chl, raise_server_exceptions=False) as cc,
        TestClient(ig, raise_server_exceptions=False) as ic,
    ):

        class Lookup:
            def habit(self, token: str, habit_id: uuid.UUID) -> Any:
                r = ac.get(
                    f"/api/activity/v1/habits/{habit_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                b = r.json()
                return (
                    None
                    if r.status_code == 404
                    else HabitInfo(
                        uuid.UUID(b["id"]), b["unit"], Decimal(str(b["target_value"])), b["status"]
                    )
                )

        class Up:
            def habit(self, token: str, habit_id: uuid.UUID) -> Any:
                r = ac.get(
                    f"/api/activity/v1/habits/{habit_id}",
                    headers={"Authorization": f"Bearer {token}"},
                )
                b = r.json()
                return (
                    None
                    if r.status_code == 404
                    else ChHabit(uuid.UUID(b["id"]), b["schedule"]["timezone"], b["status"])
                )

            def alias(self, token: str) -> str:
                return "Tester"

        ig.state.integration_service._habits = Lookup()
        chl.state.challenge_service._upstream = Up()
        w = World(urls=urls, tokens=tokens, clock=clock, activity=ac, challenge_api=cc, integration=ic, analytics=app_client, store=store,
                  projector=projector, metrics=metrics, sqs=sqs, queue=queue, dlq=dlq, events_file=tmp_path / "challenge-events.jsonl")  # fmt: skip
        yield w
        w.dispose()
    engine = create_engine(urls["migrator"])
    if w.tenants:
        t = {"t": w.tenants}
        with engine.begin() as conn:
            for sql in (
                "DELETE FROM challenge.processed_events WHERE event_id IN (SELECT event_id FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[])))",
                "DELETE FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.participations WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.challenges WHERE owner_tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM integration.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM integration.raw_events WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM integration.connections WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            ):
                conn.execute(text(sql), t)
            conn.execute(text("DELETE FROM challenge.source_watermarks"))
    engine.dispose()
