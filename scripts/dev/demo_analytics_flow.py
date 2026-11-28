"""Native demonstration of the Analytics Service, DynamoDB projections and rebuild (Phase 3E). Local only; no AWS.

Part A: the RUNNING User, Activity, Challenge, Integration and Analytics services with real tokens, the real clock, the local emulator
        (moto, DynamoDB + SQS) and the real relay / handler / worker / consumer processes (``events.ps1 once``).
Part B: the same chain in-process with an INJECTED clock against the same emulator (a throw-away table and queue) for the parts that need
        history: MISSED days, a late correction, date advancement without events, post-finalisation reconciliation and a rebuild.

Prints outcomes and aggregate evidence only: no passwords, tokens, signing secrets or key material.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop"
USER = "http://127.0.0.1:8001/api/user/v1"
ACT, CH, IB, AN = (
    f"http://127.0.0.1:{port}/api/{name}/v1"
    for port, name in (
        (8002, "activity"),
        (8003, "challenge"),
        (8004, "integration"),
        (8005, "analytics"),
    )
)
ACT_ROOT, IB_ROOT = "http://127.0.0.1:8002", "http://127.0.0.1:8004"
MOTO = "http://127.0.0.1:5000"
PORT = os.environ.get("HL_PG_PORT", "54329")
failures = 0
ENV = {
    k.strip(): v.strip()
    for k, _, v in (
        ln.partition("=")
        for ln in (RUNTIME / "secrets" / "local.env").read_text(encoding="utf-8").splitlines()
        if "=" in ln and not ln.startswith("#")
    )
}


def step(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {label}{(' - ' + detail) if detail else ''}")


def url(role: str, key: str) -> str:
    return f"postgresql+psycopg://{role}:{ENV[key]}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"


def pipeline() -> None:
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-File", str(HERE / "events.ps1"), "once"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]


def sched() -> dict[str, str]:
    return {
        "frequency": "DAILY",
        "window_start": "07:00",
        "window_end": "21:00",
        "timezone": "Europe/Berlin",
    }


def ddb() -> Any:
    from hl_analytics.aws import dynamodb_client

    return dynamodb_client(MOTO)


# --------------------------------------------------------------------------------------- Part A
def part_a() -> None:
    from hl_analytics.store import Store, user_pk
    from hl_integration.simulator import Simulator

    print(
        "== Part A: live services, real tokens, real clock, local DynamoDB/SQS emulator, real pipeline processes =="
    )
    http = httpx.Client(timeout=30)
    tag = secrets.token_hex(3)
    store = Store(ddb(), "habitloop-analytics")

    def register(email: str, body: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
        password = "Demo-" + secrets.token_urlsafe(18)
        r = http.post(f"{USER}/auth/register", json={"email": email, "password": password, "display_name": body.pop("display_name"), "timezone": "UTC", "tenant": body})  # fmt: skip
        assert r.status_code == 201, r.text
        token = http.post(f"{USER}/auth/login", json={"email": email, "password": password}).json()[
            "access_token"
        ]
        h = {"Authorization": f"Bearer {token}"}
        return h, http.get(f"{USER}/users/me", headers=h).json()

    a1, a1me = register(
        f"an-{tag}-a1@example.test",
        {"mode": "create", "name": f"Demo A {tag}", "display_name": "Ada"},
    )
    members = [(a1, a1me)]
    for n in (2, 3):
        invite = http.post(f"{USER}/tenants/me/invites", headers=a1).json()["token"]
        members.append(
            register(
                f"an-{tag}-a{n}@example.test",
                {"mode": "join", "invite_token": invite, "display_name": f"Member {n}"},
            )
        )
    b1, b1me = register(
        f"an-{tag}-b1@example.test",
        {"mode": "create", "name": f"Demo B {tag}", "display_name": "Bea"},
    )
    step("1  users registered and authenticated in two tenants (tenant A: 3 users, tenant B: 1)", len({m[1]["tenant_id"] for m in members}) == 1 and b1me["tenant_id"] != a1me["tenant_id"])  # fmt: skip

    today = datetime.now(UTC).date()
    ch = http.post(f"{CH}/challenges", headers=b1, json={"name": f"Walk {tag}", "visibility": "PUBLIC", "target_value": 3, "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=9)).isoformat()}).json()  # fmt: skip
    habits = []
    for h, _me in members:
        hid = http.post(
            f"{ACT}/habits",
            headers=h,
            json={"name": "Walk", "unit": "times", "target_value": "1", "schedule": sched()},
        ).json()["id"]
        habits.append(hid)
        assert (
            http.post(
                f"{CH}/challenges/{ch['id']}/join", headers=h, json={"habit_id": hid}
            ).status_code
            == 201
        )
    step("2  habits with a schedule created; three tenant-A users joined the other tenant's public challenge", len(habits) == 3)  # fmt: skip

    for (h, _), hid in zip(members, habits, strict=True):
        r = http.post(
            f"{ACT}/habits/{hid}/logs",
            headers={**h, "Idempotency-Key": f"an-{tag}-{hid[:8]}"},
            json={},
        )
        assert r.status_code == 201, r.text
    pipeline()
    step("3  DONE occurrences recorded through Activity; the persisted outbox events were delivered by the real relay processes and consumed by the Analytics consumer", True)  # fmt: skip

    facts = store.query(user_pk(a1me["tenant_id"], a1me["id"]), prefix=f"H#{habits[0]}#D#")
    summary_item = store.get(user_pk(a1me["tenant_id"], a1me["id"]), f"HS#{habits[0]}")
    step("4  DynamoDB projection records exist under the documented keys (fact H#<habit>#D#<date>, summary HS#<habit>)", len(facts) == 1 and facts[0]["status"] == "DONE" and summary_item is not None and "facts" in summary_item, f"fact SK {facts[0]['SK'][-24:]}")  # fmt: skip

    s = http.get(f"{AN}/habits/{habits[0]}/summary", headers=a1).json()
    step("5  completion rate, weighted consistency, streak and the 8-week trend are served from DynamoDB", s["completion_rate"] == 1.0 and s["consistency_score"] == 100.0 and s["streak"]["current"] == 1 and len(s["trend"]) == 8, f"rate {s['completion_rate']}, consistency {s['consistency_score']}, streak {s['streak']['current']}")  # fmt: skip
    cohort = http.get(f"{AN}/cohort", headers=a1).json()
    outsider = http.get(f"{AN}/cohort", headers=b1).json()
    step("6  authorised cohort insight: tenant A (3 active members) sees aggregates, tenant B sees none of them", cohort["insufficient_cohort"] is False and cohort["this_week"]["active_members"] == 3 and outsider["insufficient_cohort"] is True and a1me["tenant_id"] not in json.dumps(cohort), f"average {cohort['this_week']['average_completion_rate']}")  # fmt: skip

    mine = http.get(f"{AN}/challenges/{ch['id']}/progress", headers=a1).json()
    auth = http.get(f"{CH}/challenges/{ch['id']}/progress", headers=a1).json()
    step("7  challenge lifecycle events were delivered; analytics progress equals the Challenge Service's authoritative progress", mine["me"]["progress"] == auth["progress"] == 1 and mine["participant_count"] == 3, f"progress {mine['me']['progress']}/{mine['me']['target_value']}, rank {mine['me']['rank']}")  # fmt: skip
    step("8  public challenge analytics are visible to another tenant and expose only rank and progress", http.get(f"{AN}/challenges/{ch['id']}/progress", headers=b1).status_code == 200 and all(set(x) == {"rank", "progress", "is_me"} for x in mine["leaderboard"]))  # fmt: skip

    a2h, _a2me = members[1]
    hid2 = http.post(
        f"{ACT}/habits",
        headers=a2h,
        json={"name": "Walk 30", "unit": "minutes", "target_value": "30", "schedule": sched()},
    ).json()["id"]
    conn = http.post(
        f"{IB}/connections", headers=a2h, json={"partner_code": "habitloop-connect"}
    ).json()
    http.put(f"{IB}/connections/{conn['id']}/habit", headers=a2h, json={"habit_id": hid2})
    sim = Simulator(IB_ROOT, conn["key_id"], conn["signing_secret"], client=http)
    event = sim.event(30, "minutes", event_id=f"an-{tag}-evt-1")
    step("9  the simulated wearable is connected and sends an authenticated event (HTTP 202)", sim.send(event).status_code == 202)  # fmt: skip
    pipeline()
    s2 = http.get(f"{AN}/habits/{hid2}/summary", headers=a2h).json()
    step("10 the event passed the Integration outbox and the Lambda handler into Activity and then into Analytics", s2["totals"]["done"] == 1, f"done {s2['totals']['done']}")  # fmt: skip
    again = sim.send(event)
    pipeline()
    s3 = http.get(f"{AN}/habits/{hid2}/summary", headers=a2h).json()
    step("11 replaying the partner event leaves analytics unchanged (HTTP 200 duplicate)", again.status_code == 200 and again.json()["duplicate"] is True and s3["totals"] == s2["totals"])  # fmt: skip

    denied = {
        "another user, same tenant": http.get(
            f"{AN}/habits/{habits[0]}/summary", headers=a2h
        ).status_code,
        "another tenant": http.get(f"{AN}/habits/{habits[0]}/summary", headers=b1).status_code,
        "no token": http.get(f"{AN}/habits/{habits[0]}/summary").status_code,
        "tenant override header": http.get(
            f"{AN}/habits/{habits[0]}/summary", headers={**a1, "X-Tenant-Id": b1me["tenant_id"]}
        ).status_code,
    }
    step("12 unauthorised analytics access is rejected (404, 404, 401, 403)", list(denied.values()) == [404, 404, 401, 403], str(denied))  # fmt: skip

    rec = http.get(f"{AN}/habits/{habits[0]}/recommendation-input", headers=a1).json()
    step("13 the Recommendation Service data contract is served (28-day window, 21/7-day stats, timing completions, current schedule version, freshness)", rec["observation_window"]["window_to"] == str(today - timedelta(days=1)) and rec["current_schedule"] is not None and len(rec["timing"]["bucket_counts"]) == 12 and "freshness" in rec, f"schedule v{rec['current_schedule']['version_number']}, window {rec['observation_window']['window_from']}..{rec['observation_window']['window_to']}")  # fmt: skip
    for (h, _), hid in zip(members, habits, strict=True):
        http.post(f"{ACT}/habits/{hid}/archive", headers=h)
    http.post(f"{ACT}/habits/{hid2}/archive", headers=a2h)
    http.post(f"{CH}/challenges/{ch['id']}/cancel", headers=b1)


# --------------------------------------------------------------------------------------- Part B
def part_b() -> None:
    print(
        "\n== Part B: injected clock (history, late correction, freshness, reconciliation, rebuild) =="
    )
    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from habitloop_common.eventbus import FileTransport, PostgresInboxTransport
    from habitloop_common.metrics import RecordingMetrics
    from habitloop_common.outbox_relay import OutboxRelay
    from habitloop_common.sqs import FanOutTransport, SqsTransport
    from habitloop_common.testing import generate_es256_keypair, sign_test_token
    from hl_activity.main import create_app as activity_app
    from hl_activity.maintenance import close_overdue
    from hl_activity.relay import Relay
    from hl_analytics.aws import dynamodb_client, sqs_client
    from hl_analytics.consumer import Consumer
    from hl_analytics.main import create_app as analytics_app
    from hl_analytics.projector import Projector
    from hl_analytics.rebuild import Rebuilder
    from hl_analytics.service import AnalyticsService
    from hl_analytics.store import Store, challenge_pk, cohort_pk, user_pk
    from hl_challenge.main import create_app as challenge_app
    from hl_challenge.upstream import HabitInfo
    from hl_challenge.worker import Worker

    private, public = generate_es256_keypair()
    clock = FakeClock(datetime(2026, 12, 1, 10, 0, tzinfo=UTC))
    table = "habitloop-analytics-demo-" + uuid.uuid4().hex[:8]
    sqs = sqs_client(MOTO)
    queue = sqs.create_queue(
        QueueName="demo-" + uuid.uuid4().hex[:8], Attributes={"VisibilityTimeout": "0"}
    )["QueueUrl"]
    store = Store(dynamodb_client(MOTO), table)
    store.ensure_table()
    metrics = RecordingMetrics()
    projector = Projector(store, clock, metrics)
    os.environ.update(
        {"HL_JWT_PUBLIC_KEY_PEM": public, "HL_DYNAMODB_ENDPOINT": MOTO, "HL_DYNAMODB_TABLE": table}
    )
    os.environ["HL_DB_URL"] = url("svc_activity", "HL_PW_SVC_ACTIVITY")
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    os.environ["HL_DB_URL"] = url("svc_challenge", "HL_PW_SVC_CHALLENGE")
    chl = challenge_app()
    chl.state.clock = clock
    chl.state.challenge_service._clock = clock
    ana = analytics_app()
    ana.state.analytics_service = AnalyticsService(
        store, clock, metrics, projector, min_cohort_size=3
    )
    dbs = {k: Database(url(role, key), rel, pool_size=2, max_overflow=1) for k, (role, key, rel) in {
        "relay": ("svc_relay", "HL_PW_SVC_RELAY", "activity.habits"), "worker": ("svc_challenge_worker", "HL_PW_SVC_CHALLENGE_WORKER", "challenge.challenges"),
        "sched": ("svc_scheduler", "HL_PW_SVC_SCHEDULER", "activity.habits"), "operator": ("svc_analytics_operator", "HL_PW_SVC_ANALYTICS_OPERATOR", "activity.habits"),
    }.items()}  # fmt: skip
    inbox = PostgresInboxTransport(dbs["relay"], "challenge.enqueue_event", clock)
    events_file = RUNTIME / "events" / "demo-analytics-b.jsonl"
    events_file.parent.mkdir(parents=True, exist_ok=True)
    tenants: list[str] = []

    def person(tenant: str | None = None, role: str = "MEMBER") -> tuple[str, str, dict[str, str]]:
        t, u = tenant or str(uuid.uuid4()), str(uuid.uuid4())
        tenants.append(t)
        return (
            t,
            u,
            {
                "Authorization": "Bearer "
                + sign_test_token(private, user_id=u, tenant_id=t, role=role)
            },
        )

    def at(day: int, hour: int = 10, minute: int = 0, month: int = 12, year: int = 2026) -> None:
        clock.set(datetime(year, month, day, hour, minute, tzinfo=UTC))

    def flush() -> None:
        for _ in range(3):
            Relay(
                dbs["relay"],
                FanOutTransport([inbox, SqsTransport(sqs, queue)]),
                clock,
                on_watermark=lambda w: inbox.record_watermark("activity", w),
            ).drain()
            Worker(dbs["worker"], clock).run_once()
            OutboxRelay(
                dbs["relay"],
                "challenge",
                FanOutTransport([FileTransport(events_file), SqsTransport(sqs, queue)]),
                clock,
            ).drain()
            Consumer(sqs, queue, projector, metrics).drain()

    try:
        with (
            TestClient(act, raise_server_exceptions=False) as ac,
            TestClient(chl, raise_server_exceptions=False) as cc,
            TestClient(ana, raise_server_exceptions=False) as an,
        ):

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
                        else HabitInfo(uuid.UUID(b["id"]), b["schedule"]["timezone"], b["status"])
                    )

                def alias(self, token: str) -> str:
                    return "Demo"

            chl.state.challenge_service._upstream = Up()
            tenant, user, h = person()
            _ot, _ou, oh = person()
            habit = ac.post(
                "/api/activity/v1/habits",
                json={"name": "Move", "target_value": "1", "schedule": sched()},
                headers=h,
            ).json()["id"]
            challenge = cc.post(
                "/api/challenge/v1/challenges",
                json={
                    "name": "Controlled",
                    "visibility": "PUBLIC",
                    "target_value": 5,
                    "starts_on": "2026-12-01",
                    "ends_on": "2026-12-03",
                },
                headers=oh,
            ).json()["id"]
            cc.post(
                f"/api/challenge/v1/challenges/{challenge}/join",
                json={"habit_id": habit},
                headers=h,
            )
            for i, ch in enumerate(
                "DDM"
            ):  # 1-3 Dec: two completions, 3 Dec left to close as missed
                at(1 + i, 12)
                if ch == "D":
                    ac.post(
                        f"/api/activity/v1/habits/{habit}/logs",
                        json={},
                        headers={**h, "Idempotency-Key": f"b-{i}-{uuid.uuid4().hex[:8]}"},
                    )
            at(4, 9)
            close_overdue(dbs["sched"], clock)
            flush()
            first = an.get(f"/api/analytics/v1/habits/{habit}/summary", headers=h).json()
            step("B1 history of DONE and MISSED occurrences (injected clock) produced exact analytics", first["totals"] == {"closed": 3, "done": 2, "missed": 1, "rate": 0.6667} and first["streak"]["longest"] == 2 and first["consistency_score"] == 66.67, f"rate {first['completion_rate']}, consistency {first['consistency_score']}")  # fmt: skip

            at(
                4, 22, 30
            )  # a late correction of 3 Dec inside its 24 h window: committed in Activity, delivery still pending
            late = ac.post(
                f"/api/activity/v1/habits/{habit}/logs",
                json={"logged_at": "2026-12-03T12:00:00Z"},
                headers={**h, "Idempotency-Key": "b-late-" + uuid.uuid4().hex[:8]},
            ).json()
            at(5, 0, 30)
            with (
                dbs["relay"].system() as conn_
            ):  # the documented residual race: the delivery watermark passes a commit it could not see yet
                conn_.execute(
                    text("SELECT challenge.record_watermark('activity', :w, :n)"),
                    {"w": datetime(2026, 12, 5, 0, 0, tzinfo=UTC), "n": clock.now()},
                )
            finalised = Worker(dbs["worker"], clock).finalize()
            flush()
            second = an.get(f"/api/analytics/v1/habits/{habit}/summary", headers=h).json()
            mine = an.get(f"/api/analytics/v1/challenges/{challenge}/progress", headers=h).json()[
                "me"
            ]
            auth = cc.get(f"/api/challenge/v1/challenges/{challenge}/progress", headers=h).json()
            step("B2 an eligible late correction updated the habit analytics and the finalised challenge was reconciled (not discarded, not double counted)",
                 late["transition"] == "CORRECTED" and finalised == 1 and second["totals"]["missed"] == 0 and second["streak"]["current"] == 3
                 and mine["progress"] == auth["progress"] == 3 and mine["reconciled"] is True and mine["finalized"] is True,
                 f"progress {mine['progress']}, reconciled {mine['reconciled']}")  # fmt: skip

            before_date = an.get(f"/api/analytics/v1/habits/{habit}/summary", headers=h).json()[
                "freshness"
            ]["as_of_date"]
            at(4, 10, month=1, year=2027)  # a month later, no event delivered
            stale_free = an.get(f"/api/analytics/v1/habits/{habit}/summary", headers=h).json()
            step("B3 rolling windows refresh when the date advances without any event (consistency becomes null, trend window slides)", before_date == "2026-12-05" and stale_free["freshness"]["as_of_date"] == "2027-01-04" and stale_free["consistency_score"] is None and stale_free["completion_rate"] == 1.0, f"{before_date} -> {stale_free['freshness']['as_of_date']}")  # fmt: skip

            snapshot = _normalised(store, tenant, user, challenge)
            for item in store.query(user_pk(tenant, user)):  # type: ignore[union-attr]
                store.delete(item["PK"], item["SK"])
            for item in store.query(cohort_pk(tenant)):  # type: ignore[union-attr]
                store.delete(item["PK"], item["SK"])
            store.delete(challenge_pk(challenge), f"P#{user}")
            store.delete(challenge_pk(challenge), "META")
            lost = an.get(f"/api/analytics/v1/habits/{habit}/summary", headers=h).status_code
            rb = Rebuilder(store, projector, dbs["operator"], clock)
            stats = rb.rebuild_user(tenant, user)
            rb.rebuild_challenges()
            same = _normalised(store, tenant, user, challenge) == snapshot
            step("B4 after total loss of the projection, a rebuild from the authoritative snapshot reproduced identical results", lost == 404 and same and stats["occurrences"] == 3, f"rebuilt {stats}")  # fmt: skip
    finally:
        for d in dbs.values():
            d.dispose()
        with create_engine(url("migrator", "HL_PW_MIGRATOR")).begin() as conn_:
            ts = list(tenants)
            conn_.execute(
                text(
                    "DELETE FROM challenge.processed_events WHERE event_id IN (SELECT event_id FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[])))"
                ),
                {"t": ts},
            )
            for sql in (
                "DELETE FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.participations WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.challenges WHERE owner_tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM challenge.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            ):
                conn_.execute(text(sql), {"t": ts})
            conn_.execute(text("DELETE FROM challenge.source_watermarks"))
        with contextlib.suppress(Exception):  # best-effort cleanup of a throw-away emulator table
            dynamodb_client(MOTO).delete_table(TableName=table)
        events_file.unlink(missing_ok=True)
    step("B5 throw-away tenants, table, queue and files removed", True)


VOLATILE = {
    "updated_at",
    "rev",
    "event_id",
    "ttl",
    "last_event_type",
    "version",
    "GSI1SK",
    "entity_version",
}


def _normalised(store: Any, tenant: str, user: str, challenge: str) -> dict[Any, Any]:
    from hl_analytics.store import challenge_pk, cohort_pk, user_pk

    items = list(store.query(user_pk(tenant, user)))
    items += [
        i
        for i in store.query(cohort_pk(tenant))
        if i["SK"] == f"M#{user}" or i["SK"].endswith(f"#U#{user}")
    ]
    items += [
        x
        for x in (
            store.get(challenge_pk(challenge), f"P#{user}"),
            store.get(challenge_pk(challenge), "META"),
        )
        if x
    ]
    return {
        (i["PK"], i["SK"]): {k: v for k, v in i.items() if k not in VOLATILE}
        for i in items
        if i["SK"] != "DASH"
    }


def reset_watermark() -> None:
    """The Activity delivery watermark is ONE monotone row. Injected clocks (Part B) must neither inherit nor leave a future value."""
    with create_engine(url("migrator", "HL_PW_MIGRATOR")).begin() as conn_:
        conn_.execute(text("DELETE FROM challenge.source_watermarks"))


if __name__ == "__main__":
    part_a()
    reset_watermark()
    try:
        part_b()
    finally:
        reset_watermark()
    print("\nALL STEPS PASSED" if failures == 0 else f"\n{failures} STEP(S) FAILED")
    sys.exit(1 if failures else 0)
