"""Fixtures for Recommendation tests: the REAL Activity, Analytics and Recommendation apps wired together in-process.

* Activity runs against the real PostgreSQL runtime roles; Analytics against the DynamoDB/SQS emulator (moto), fed by the real
  Activity relay and the real analytics consumer; Recommendation talks to both through its real ``HttpUpstream`` over an
  in-process transport (so header names, status mapping and token forwarding are the production code paths).
* One injected clock drives all three services; the host clock is never touched.
* ``Link`` can fail the Activity call before it is sent (outage before commit) or after Activity committed (lost response).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from habitloop_common.clock import FakeClock
from habitloop_common.metrics import RecordingMetrics
from habitloop_common.testing import generate_es256_keypair, sign_test_token
from hl_analytics.aws import dynamodb_client, sqs_client
from hl_analytics.main import create_app as analytics_app
from hl_analytics.projector import Projector
from hl_analytics.service import AnalyticsService
from hl_analytics.store import Store

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
REC = "/api/recommendation/v1"
ACT = "/api/activity/v1"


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


class Tokens:
    def __init__(self, private_pem: str) -> None:
        self._private = private_pem

    def raw(self, tenant: str, user: str, role: str = "MEMBER") -> str:
        return sign_test_token(self._private, user_id=user, tenant_id=tenant, role=role)

    def header(self, tenant: str, user: str, role: str = "MEMBER") -> dict[str, str]:
        return {"Authorization": "Bearer " + self.raw(tenant, user, role)}


@pytest.fixture
def tokens(keypair: tuple[str, str]) -> Tokens:
    return Tokens(keypair[0])


@dataclass
class Person:
    tenant_id: str
    user_id: str
    auth: dict[str, str]


class Link(httpx.BaseTransport):
    """Routes the Recommendation Service's HTTP calls to the in-process Activity and Analytics apps, with fault injection."""

    def __init__(self, activity: TestClient, analytics: TestClient) -> None:
        self.apps = {"activity.test": activity, "analytics.test": analytics}
        self.fail_before_patch = 0  # Activity unreachable: the PATCH is never delivered
        self.fail_after_patch = 0  # Activity COMMITTED but the response is lost
        self.calls: list[tuple[str, str, dict[str, str]]] = []
        self.before_patch: Callable[[], None] | None = (
            None  # runs before the PATCH is delivered (e.g. a concurrent manual edit)
        )
        self.after_patch: Callable[[], None] | None = (
            None  # runs after Activity committed, before the response returns
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path, dict(request.headers)))
        is_patch = request.method == "PATCH"
        if is_patch and self.fail_before_patch > 0:
            self.fail_before_patch -= 1
            raise httpx.ConnectError("activity unreachable", request=request)
        if is_patch and self.before_patch is not None:
            hook, self.before_patch = self.before_patch, None
            hook()
        client = self.apps[request.url.host]
        response = client.request(
            request.method, request.url.path, headers=dict(request.headers), content=request.content
        )
        if is_patch and self.after_patch is not None:
            hook, self.after_patch = self.after_patch, None
            hook()
        if is_patch and self.fail_after_patch > 0:
            self.fail_after_patch -= 1
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=response.content,
            request=request,
        )


@dataclass
class World:
    urls: dict[str, str]
    tokens: Tokens
    clock: FakeClock
    activity: TestClient
    analytics: TestClient
    rec: TestClient
    link: Link
    store: Store
    projector: Projector
    metrics: RecordingMetrics
    sqs: Any
    queue: str
    dlq: str
    tenants: list[str] = field(default_factory=list)
    _dbs: list[Any] = field(default_factory=list)
    _cache: dict[tuple[str, str], Any] = field(default_factory=dict)

    # ---- people, habits, history --------------------------------------------------------------------------
    def person(self, tenant: str | None = None, role: str = "MEMBER") -> Person:
        tenant = tenant or str(uuid.uuid4())
        if tenant not in self.tenants:
            self.tenants.append(tenant)
        user = str(uuid.uuid4())
        return Person(tenant, user, self.tokens.header(tenant, user, role))

    def at(self, year: int, month: int, day: int, hour: int = 10, minute: int = 0) -> datetime:
        moment = datetime(year, month, day, hour, minute, tzinfo=UTC)
        self.clock.set(moment)
        return moment

    def habit(self, who: Person, *, frequency: str = "DAILY", weekdays: list[int] | None = None, start: str = "07:00",
              end: str = "21:00", tz: str = "Europe/Berlin") -> str:  # fmt: skip
        schedule: dict[str, Any] = {
            "frequency": frequency,
            "window_start": start,
            "window_end": end,
            "timezone": tz,
        }
        if weekdays:
            schedule["weekdays"] = weekdays
        r = self.activity.post(
            f"{ACT}/habits", json={"name": "Move", "schedule": schedule}, headers=who.auth
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def history(self, who: Person, habit: str, first: date, days: int, hour_of: Any) -> None:
        """For each local day (Berlin = UTC+1 in winter) from ``first``: log at ``hour_of(date)`` local time, or leave the day to
        close as MISSED when ``hour_of`` returns None. Afterwards the clock is parked on the morning after the last day."""
        from hl_activity.maintenance import materialize_all

        for i in range(days):
            day = first + timedelta(days=i)
            self.clock.set(datetime(day.year, day.month, day.day, 6, 0, tzinfo=UTC))
            materialize_all(self.db("scheduler", "activity.habits"), self.clock)
            hour = hour_of(day)
            if hour is None:
                continue
            h, m = divmod(round(hour * 60), 60)
            local = datetime(day.year, day.month, day.day, h, m, tzinfo=UTC) - timedelta(hours=1)
            self.clock.set(local + timedelta(minutes=5))
            r = self.activity.post(
                f"{ACT}/habits/{habit}/logs",
                json={"logged_at": local.isoformat()},
                headers={**who.auth, "Idempotency-Key": uuid.uuid4().hex},
            )
            assert r.status_code == 201, r.text
        end = first + timedelta(days=days)
        self.at(end.year, end.month, end.day, 10)
        self.close_days()

    def close_days(self) -> int:
        from hl_activity.maintenance import close_overdue

        return close_overdue(self.db("scheduler", "activity.habits"), self.clock)

    def flush(self, rounds: int = 2) -> None:
        """Activity outbox -> relay -> queue -> analytics consumer -> DynamoDB."""
        from habitloop_common.sqs import SqsTransport
        from hl_activity.relay import Relay
        from hl_analytics.consumer import Consumer

        for _ in range(rounds):
            Relay(
                self.db("relay", "activity.habits"), SqsTransport(self.sqs, self.queue), self.clock
            ).drain()
            Consumer(self.sqs, self.queue, self.projector, self.metrics, dlq_url=self.dlq).drain()

    # ---- API shortcuts --------------------------------------------------------------------------------------
    def generate(self, who: Person, habit: str) -> Any:
        return self.rec.post(
            f"{REC}/recommendations/generate", json={"habit_id": habit}, headers=who.auth
        )

    def accept(self, who: Person, rec_id: str) -> Any:
        return self.rec.post(f"{REC}/recommendations/{rec_id}/accept", headers=who.auth)

    def dismiss(self, who: Person, rec_id: str, reason: str | None = None) -> Any:
        return self.rec.post(
            f"{REC}/recommendations/{rec_id}/dismiss",
            json={"reason": reason} if reason else {},
            headers=who.auth,
        )

    def versions(self, who: Person, habit: str) -> list[dict[str, Any]]:
        return list(
            self.activity.get(f"{ACT}/habits/{habit}/schedule-versions", headers=who.auth).json()
        )

    def prepare(self, who: Person, habit: str, first: date, days: int, hour_of: Any) -> None:
        """History + asynchronous processing, then the analytics view is ready for ``generate``."""
        self.history(who, habit, first, days, hour_of)
        self.flush()

    def db(self, role: str, relation: str) -> Any:
        from habitloop_common.database import Database

        key = (role, relation)
        if key not in self._cache:
            self._cache[key] = Database(self.urls[role], relation, pool_size=2, max_overflow=1)
            self._dbs.append(self._cache[key])
        return self._cache[key]

    def dispose(self) -> None:
        for d in self._dbs:
            d.dispose()


@pytest.fixture
def urls() -> dict[str, str]:
    wanted = {
        "migrator": "HL_TEST_MIGRATOR_URL", "activity": "HL_TEST_DB_URL_ACTIVITY", "recommendation": "HL_TEST_DB_URL_RECOMMENDATION",
        "relay": "HL_TEST_DB_URL_RELAY", "scheduler": "HL_TEST_DB_URL_SCHEDULER", "user": "HL_TEST_DB_URL_USER",
        "challenge": "HL_TEST_DB_URL_CHALLENGE", "superuser": "HL_TEST_SUPERUSER_URL",
    }  # fmt: skip
    found = {k: os.environ.get(v) for k, v in wanted.items()}
    if not all(found.values()):
        pytest.skip("local PostgreSQL URLs not provided (run scripts/dev/test.ps1 -Integration)")
    return {k: str(v) for k, v in found.items()}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, urls: dict[str, str], keypair: tuple[str, str], clock: FakeClock, tokens: Tokens,
          moto_endpoint: str, tmp_path: Path) -> Iterator[World]:  # fmt: skip
    from hl_activity.main import create_app as activity_app
    from hl_recommendation.main import create_app as rec_app
    from hl_recommendation.upstream import HttpUpstream
    from sqlalchemy import create_engine, text

    table = "rec-" + uuid.uuid4().hex[:12]
    store = Store(dynamodb_client(moto_endpoint), table)
    store.ensure_table()
    metrics = RecordingMetrics()
    projector = Projector(store, clock, metrics)
    sqs = sqs_client(moto_endpoint)
    queue = sqs.create_queue(
        QueueName="rec-" + uuid.uuid4().hex[:10], Attributes={"VisibilityTimeout": "0"}
    )["QueueUrl"]
    dlq = sqs.create_queue(QueueName="rec-dlq-" + uuid.uuid4().hex[:10])["QueueUrl"]
    monkeypatch.setenv("HL_JWT_PUBLIC_KEY_PEM", keypair[1])
    monkeypatch.setenv("HL_DYNAMODB_ENDPOINT", moto_endpoint)
    monkeypatch.setenv("HL_DYNAMODB_TABLE", table)
    monkeypatch.setenv("HL_DB_URL", urls["activity"])
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    ana = analytics_app()
    ana.state.analytics_service = AnalyticsService(
        store, clock, metrics, projector, min_cohort_size=3
    )
    with (
        TestClient(act, raise_server_exceptions=False) as ac,
        TestClient(ana, raise_server_exceptions=False) as an,
    ):
        link = Link(ac, an)
        upstream = HttpUpstream("http://activity.test", "http://analytics.test", transport=link)
        monkeypatch.setenv("HL_DB_URL", urls["recommendation"])
        rec = rec_app(upstream=upstream)
        rec.state.recommendation_service._clock = clock
        with TestClient(rec, raise_server_exceptions=False) as rc:
            w = World(urls=urls, tokens=tokens, clock=clock, activity=ac, analytics=an, rec=rc, link=link, store=store,
                      projector=projector, metrics=metrics, sqs=sqs, queue=queue, dlq=dlq)  # fmt: skip
            yield w
            w.dispose()
    engine = create_engine(urls["migrator"])
    if w.tenants:
        t = {"t": w.tenants}
        with engine.begin() as conn:
            conn.execute(
                text(
                    "DELETE FROM recommendation.recommendations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"
                ),
                t,
            )
            conn.execute(
                text("DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
            )
            conn.execute(
                text("DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
            )
    engine.dispose()
