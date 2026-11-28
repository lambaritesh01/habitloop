"""Native demonstration of the Integration Service, the wearable simulator and the local event pipeline (Phase 3D).

Part A: live HTTP against the RUNNING User, Activity, Challenge and Integration services (real tokens, real clock). The
        asynchronous stages run as REAL processes through ``events.ps1 once`` (Integration relay -> Lambda handler ->
        Activity -> Activity relay -> Challenge worker -> Challenge relay).
Part B: the same pipeline in-process with an injected clock (recoverable failure, dead letter and replay, an eligible
        delayed correction, watermark-based finalisation) using throw-away tenants and a throw-away key pair.

Prints outcomes and aggregate evidence only: no passwords, tokens, signing secrets or key material. Local only; no AWS.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop"
SECRETS = RUNTIME / "secrets"
USER = "http://127.0.0.1:8001/api/user/v1"
ACT_ROOT, CH_ROOT, IB_ROOT = (
    "http://127.0.0.1:8002",
    "http://127.0.0.1:8003",
    "http://127.0.0.1:8004",
)
ACT, CH, IB = (
    ACT_ROOT + "/api/activity/v1",
    CH_ROOT + "/api/challenge/v1",
    IB_ROOT + "/api/integration/v1",
)
PORT = os.environ.get("HL_PG_PORT", "54329")
EVENTS_FILE = RUNTIME / "events" / "challenge-events.jsonl"
failures = 0


def step(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {label}{(' - ' + detail) if detail else ''}")


ENV = {
    k.strip(): v.strip()
    for k, _, v in (
        ln.partition("=")
        for ln in (SECRETS / "local.env").read_text(encoding="utf-8").splitlines()
        if "=" in ln and not ln.startswith("#")
    )
}


def url(role: str, key: str) -> str:
    return f"postgresql+psycopg://{role}:{ENV[key]}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"


def evidence(sql: str, **params):
    """Read-only evidence query as the schema owner (never used to change data)."""
    with create_engine(url("migrator", "HL_PW_MIGRATOR")).connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def pipeline() -> None:
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-File", str(HERE / "events.ps1"), "once"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr[-300:]


def sched(**over):
    return {
        "frequency": "DAILY",
        "window_start": "07:00",
        "window_end": "21:00",
        "timezone": "Europe/Berlin",
        **over,
    }


# --------------------------------------------------------------------------------------- Part A
def part_a() -> None:
    from hl_integration.simulator import Simulator

    print(
        "== Part A: live services, real tokens, real clock, real relay/handler/worker processes =="
    )
    http = httpx.Client(timeout=30)
    tag = secrets.token_hex(3)

    def register(email, body):
        password = "Demo-" + secrets.token_urlsafe(18)
        r = http.post(f"{USER}/auth/register", json={"email": email, "password": password, "display_name": body.pop("display_name"), "timezone": "UTC", "tenant": body})  # fmt: skip
        assert r.status_code == 201, r.text
        token = http.post(f"{USER}/auth/login", json={"email": email, "password": password}).json()[
            "access_token"
        ]
        h = {"Authorization": f"Bearer {token}"}
        return h, http.get(f"{USER}/users/me", headers=h).json()

    owner, _owner_me = register(
        f"ig-{tag}-o@example.test",
        {"mode": "create", "name": f"Demo Owner {tag}", "display_name": "Olga O"},
    )
    me, me_me = register(
        f"ig-{tag}-u@example.test",
        {"mode": "create", "name": f"Demo User {tag}", "display_name": "Uma U"},
    )
    step("1  user registered and authenticated (token issued by the User Service, never printed)", bool(me_me["id"]), "two tenants: challenge owner and participant")  # fmt: skip

    r = http.post(
        f"{ACT}/habits",
        headers=me,
        json={"name": "Walk", "unit": "minutes", "target_value": "30", "schedule": sched()},
    )
    habit = r.json()["id"]
    step("2  habit created (daily, target 30 minutes)", r.status_code == 201)

    today = datetime.now(UTC).date()
    ch = http.post(f"{CH}/challenges", headers=owner, json={"name": f"Walk {tag}", "visibility": "PUBLIC", "target_value": 2, "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=9)).isoformat()}).json()  # fmt: skip
    joined = http.post(f"{CH}/challenges/{ch['id']}/join", headers=me, json={"habit_id": habit})
    step("3  eligible public challenge joined with the validated habit", joined.status_code == 201)
    participation = joined.json()["participation_id"]

    partners = http.get(f"{IB}/partners", headers=me).json()
    conn = http.post(
        f"{IB}/connections", headers=me, json={"partner_code": "habitloop-connect"}
    ).json()
    again = http.get(f"{IB}/connections/{conn['id']}", headers=me).json()
    step("4  HabitLoop Connect connected; the signing secret was shown once and is not retrievable", [p["code"] for p in partners] == ["habitloop-connect"] and conn["signing_secret"].startswith("hlc_") and "signing_secret" not in again)  # fmt: skip
    mapped = http.put(f"{IB}/connections/{conn['id']}/habit", headers=me, json={"habit_id": habit})
    step("5  connection associated with the caller's own habit (verified through Activity)", mapped.status_code == 200 and mapped.json()["habit_unit"] == "minutes")  # fmt: skip

    sim = Simulator(IB_ROOT, conn["key_id"], conn["signing_secret"], client=http)
    event_id = f"demo-{tag}-0001"
    sent = sim.send(sim.event(30, "minutes", event_id=event_id))
    raw_id = sent.json()["raw_event_id"]
    step("6  authenticated simulated wearable event accepted (HTTP 202)", sent.status_code == 202 and not sent.json()["duplicate"])  # fmt: skip
    raw = evidence("SELECT * FROM integration.raw_events WHERE id = :i", i=raw_id)[0]
    box = evidence("SELECT * FROM integration.outbox WHERE aggregate_id = :i", i=raw_id)[0]
    step("7  raw event persisted with trusted identity and a transactional outbox record (not yet delivered)",
         str(raw["tenant_id"]) == me_me["tenant_id"] and str(raw["habit_id"]) == habit and raw["status"] == "RECEIVED"
         and raw["payload"]["value"] == 30 and box["published_at"] is None,
         f"status {raw['status']}, outbox pending")  # fmt: skip

    pipeline()  # integration relay -> local Lambda transport -> actual handler -> Activity -> ... -> Challenge
    raw = evidence("SELECT * FROM integration.raw_events WHERE id = :i", i=raw_id)[0]
    box = evidence("SELECT * FROM integration.outbox WHERE aggregate_id = :i", i=raw_id)[0]
    step("8  the outbox event was delivered through the LOCAL transport (not AWS) to the actual Lambda handler",
         box["transport"] == "local-lambda" and box["published_at"] is not None, f"transport {box['transport']}")  # fmt: skip
    logs = evidence("SELECT * FROM activity.activity_logs WHERE habit_id = :h", h=habit)
    step("9  the handler validated and normalised the event into a trusted INTEGRATION activity log",
         raw["status"] == "PROCESSED" and raw["outcome_code"] == "COMPLETED" and len(logs) == 1 and logs[0]["source"] == "INTEGRATION"
         and logs[0]["ingested_at"] == raw["ingested_at"], f"outcome {raw['outcome_code']}")  # fmt: skip
    occ = evidence(
        "SELECT status FROM activity.occurrences WHERE habit_id = :h AND status = 'DONE'", h=habit
    )
    step("10 the occurrence became DONE (target met)", len(occ) == 1)
    delivered = evidence(
        "SELECT transport FROM activity.outbox WHERE tenant_id = :t AND event_type = 'activity.occurrence.completed'",
        t=me_me["tenant_id"],
    )
    step(
        "11 the resulting Activity event was delivered (local transport)",
        [d["transport"] for d in delivered] in (["local-inbox"], ["local-fanout"]),
    )
    prog = http.get(f"{CH}/challenges/{ch['id']}/progress", headers=me).json()
    step("12 Challenge progress increased from the integration-generated completion", prog["progress"] == 1 and prog["entries"][0]["reason"] == "COUNTED", "progress 1/2")  # fmt: skip

    replay = sim.send(
        sim.event(
            30,
            "minutes",
            event_id=event_id,
            occurred_at=datetime.fromisoformat(raw["payload"]["occurred_at"]),
        )
    )
    step("13 the original event was replayed by the partner: accepted as an identical duplicate (HTTP 200)", replay.status_code == 200 and replay.json()["duplicate"] is True and replay.json()["raw_event_id"] == raw_id)  # fmt: skip
    pipeline()
    logs = evidence("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)
    step("14 no duplicate activity log and no duplicate challenge progress", len(logs) == 1 and http.get(f"{CH}/challenges/{ch['id']}/progress", headers=me).json()["progress"] == 1)  # fmt: skip

    bad = sim.send(sim.event(-5, "minutes", event_id=f"demo-{tag}-bad1"))
    pipeline()
    history = http.get(f"{IB}/events", headers=me).json()
    rejected = [e for e in history if e["external_event_id"] == f"demo-{tag}-bad1"]
    step("15 an invalid business event was kept as evidence and rejected with a reason (no activity credit)", bad.status_code == 202 and rejected[0]["status"] == "REJECTED" and rejected[0]["outcome_code"] == "VALUE_INVALID", f"outcome {rejected[0]['outcome_code']}")  # fmt: skip

    wrong = [
        sim.run(s, value=30, target=30, unit="minutes")[0][1]
        for s in ("bad-signature", "tampered", "stale", "unknown-key")
    ]
    http.post(f"{IB}/connections/{conn['id']}/disconnect", headers=me)
    revoked = sim.send(sim.event(30, "minutes", event_id=f"demo-{tag}-0002"))
    step("16 forged, tampered, stale and unknown-key requests were refused (401) and a revoked connection is refused (403)", wrong == [401, 401, 401, 401] and revoked.status_code == 403, f"statuses {wrong} + {revoked.status_code}")  # fmt: skip

    lines = (
        [json.loads(x) for x in EVENTS_FILE.read_text(encoding="utf-8").splitlines()]
        if EVENTS_FILE.exists()
        else []
    )
    mine = [e for e in lines if e["data"].get("participation_id") == participation]
    types = [e["type"] for e in mine]
    blob = json.dumps(mine)
    step("17 Challenge lifecycle events (joined, progressed) were published through the outbox relay to a consumer file",
         "challenge.participation.joined" in types and "challenge.participation.progressed" in types
         and "Uma" not in blob and "@example.test" not in blob and me_me["tenant_id"] in blob,
         f"{types}")  # fmt: skip
    http.post(f"{ACT}/habits/{habit}/archive", headers=me)
    http.post(f"{CH}/challenges/{ch['id']}/cancel", headers=owner)


# --------------------------------------------------------------------------------------- Part B
def part_b() -> None:
    print(
        "\n== Part B: injected clock (recoverable failure, replay, delayed correction, watermark finalisation) =="
    )
    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from habitloop_common.eventbus import PostgresInboxTransport
    from habitloop_common.testing import generate_es256_keypair, sign_test_token
    from hl_activity.main import create_app as activity_app
    from hl_activity.relay import Relay
    from hl_challenge.main import create_app as challenge_app
    from hl_challenge.upstream import HabitInfo as ChHabit
    from hl_challenge.worker import Worker
    from hl_integration.lambda_handler import make_handler
    from hl_integration.main import create_app as integration_app
    from hl_integration.normalizer import Processor, WorkerRepository
    from hl_integration.relay import build_relay
    from hl_integration.simulator import Simulator
    from hl_integration.upstream import HabitInfo
    from sqlalchemy.exc import OperationalError

    private, public = generate_es256_keypair()
    clock = FakeClock(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    os.environ.update(
        {"HL_JWT_PUBLIC_KEY_PEM": public, "HL_PARTNER_MASTER_KEY": secrets.token_urlsafe(48)}
    )
    os.environ["HL_DB_URL"] = url("svc_activity", "HL_PW_SVC_ACTIVITY")
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    os.environ["HL_DB_URL"] = url("svc_challenge", "HL_PW_SVC_CHALLENGE")
    chl = challenge_app()
    chl.state.clock = clock
    chl.state.challenge_service._clock = clock
    os.environ["HL_DB_URL"] = url("svc_integration", "HL_PW_SVC_INTEGRATION")
    ig = integration_app()
    ig.state.clock = clock
    ig.state.integration_service._clock = clock

    tenant, user, owner_tenant, owner = (str(uuid.uuid4()) for _ in range(4))
    tenant2 = str(uuid.uuid4())  # the second participant's tenant, created below

    def tok(t, u):
        return {
            "Authorization": "Bearer "
            + sign_test_token(private, user_id=u, tenant_id=t, role="MEMBER")
        }

    me, boss = tok(tenant, user), tok(owner_tenant, owner)
    dbs = {r: Database(url(*cfg), rel) for r, cfg, rel in (
        ("relay", ("svc_relay", "HL_PW_SVC_RELAY"), "activity.habits"),
        ("cworker", ("svc_challenge_worker", "HL_PW_SVC_CHALLENGE_WORKER"), "challenge.challenges"),
        ("iworker", ("svc_integration_worker", "HL_PW_SVC_INTEGRATION_WORKER"), "integration.raw_events"))}  # fmt: skip
    transport = PostgresInboxTransport(dbs["relay"], "challenge.enqueue_event", clock)
    arelay = Relay(
        dbs["relay"],
        transport,
        clock,
        on_watermark=lambda w: transport.record_watermark("activity", w),
    )
    cworker = Worker(dbs["cworker"], clock)

    class Flaky(WorkerRepository):
        broken = True

        def apply_activity_log(self, ev, event, correlation):
            if self.broken:
                raise OperationalError("SELECT 1", {}, Exception("connection reset"))
            return super().apply_activity_log(ev, event, correlation)

    try:
        with (
            TestClient(act, raise_server_exceptions=False) as ac,
            TestClient(chl, raise_server_exceptions=False) as cc,
            TestClient(ig, raise_server_exceptions=False) as ic,
        ):

            class Lookup:
                def habit(self, token, habit_id):
                    r = ac.get(
                        f"/api/activity/v1/habits/{habit_id}",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    b = r.json()
                    return (
                        None
                        if r.status_code == 404
                        else HabitInfo(
                            uuid.UUID(b["id"]),
                            b["unit"],
                            Decimal(str(b["target_value"])),
                            b["status"],
                        )
                    )

            class Up:
                def habit(self, token, habit_id):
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

                def alias(self, token):
                    return "Demo Runner"

            ig.state.integration_service._habits = Lookup()
            chl.state.challenge_service._upstream = Up()
            habit = ac.post(
                "/api/activity/v1/habits",
                json={"name": "Walk", "unit": "minutes", "target_value": "30", "schedule": sched()},
                headers=me,
            ).json()["id"]
            challenge = cc.post(
                "/api/challenge/v1/challenges",
                json={
                    "name": "Controlled",
                    "visibility": "PUBLIC",
                    "target_value": 1,
                    "starts_on": "2026-12-05",
                    "ends_on": "2026-12-05",
                },
                headers=boss,
            ).json()["id"]
            joined = cc.post(
                f"/api/challenge/v1/challenges/{challenge}/join",
                json={"habit_id": habit},
                headers=me,
            ).json()
            # a second participant whose completion will stay undelivered while the "relay is down" (step B4)
            user2 = str(uuid.uuid4())
            late = tok(tenant2, user2)
            habit2 = ac.post(
                "/api/activity/v1/habits",
                json={"name": "Walk", "unit": "minutes", "target_value": "30", "schedule": sched()},
                headers=late,
            ).json()["id"]
            joined2 = cc.post(
                f"/api/challenge/v1/challenges/{challenge}/join",
                json={"habit_id": habit2},
                headers=late,
            ).json()
            conn = ic.post(
                "/api/integration/v1/connections",
                json={"partner_code": "habitloop-connect"},
                headers=me,
            ).json()
            ic.put(
                f"/api/integration/v1/connections/{conn['id']}/habit",
                json={"habit_id": habit},
                headers=me,
            )
            sim = Simulator(
                "http://testserver",
                conn["key_id"],
                conn["signing_secret"],
                client=ic,
                now=lambda: clock.now().timestamp(),
            )

            def progress():
                return cc.get(
                    f"/api/challenge/v1/challenges/{challenge}/progress", headers=me
                ).json()

            flaky = Flaky(dbs["iworker"])
            relay = build_relay(
                dbs["relay"],
                make_handler(Processor(flaky, clock, max_attempts=3)),
                clock,
                max_attempts=3,
            )

            # 17 a recoverable processing failure: bounded retries, dead letter, operator replay, no duplicate credit
            clock.set(
                datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
            )  # a day later: the 5 Dec occurrence is MISSED, window still open
            raw_id = sim.send(
                sim.event(
                    30,
                    "minutes",
                    occurred_at=datetime(2026, 12, 5, 10, 0, tzinfo=UTC),
                    event_id="partb-late-0001",
                )
            ).json()["raw_event_id"]
            seen = []
            for _ in range(3):
                relay.run_once()
                seen.append(
                    evidence(
                        "SELECT status, attempts FROM integration.raw_events WHERE id = :i",
                        i=raw_id,
                    )[0]
                )
                clock.set(clock.now() + timedelta(seconds=30))
            with dbs["iworker"].system() as c:
                replayed = c.execute(
                    text("SELECT integration.worker_replay(:i, :n)"),
                    {"i": raw_id, "n": clock.now()},
                ).scalar_one()
            flaky.broken = False
            relay.drain()
            final = evidence(
                "SELECT status, outcome_code FROM integration.raw_events WHERE id = :i", i=raw_id
            )[0]
            step("B1 a recoverable failure was retried (bounded), dead-lettered, replayed by the operator and then succeeded",
                 [s["status"] for s in seen] == ["RETRY", "RETRY", "DEAD"] and replayed and final["status"] == "PROCESSED",
                 f"{[(s['status'], s['attempts']) for s in seen]} -> {final['status']}/{final['outcome_code']}")  # fmt: skip
            logs = evidence("SELECT 1 FROM activity.activity_logs WHERE habit_id = :h", h=habit)
            step("B2 the eligible delayed correction (MISSED -> DONE inside the 24h window) was applied once", final["outcome_code"] == "CORRECTED" and len(logs) == 1)  # fmt: skip
            arelay.drain()
            cworker.run_once()
            p = progress()
            step("B3 the correction raised Challenge progress (state-change time counts, delivery delay does not)", p["progress"] == 1 and p["status"] == "COMPLETED" and p["entries"][0]["reason"] == "COUNTED", f"progress {p['progress']}, {p['status']}")  # fmt: skip

            ac.post(
                f"/api/activity/v1/habits/{habit2}/logs",
                json={"value": "30", "logged_at": "2026-12-05T11:00:00Z"},
                headers={**late, "Idempotency-Key": "partb-hold-0001"},
            )  # committed, NOT delivered
            freeze = datetime.fromisoformat(joined["freeze_at"].replace("Z", "+00:00"))
            clock.set(
                freeze + timedelta(hours=5)
            )  # hours past the freeze while the Activity relay is "down"

            class Down:
                name = "down"

                def deliver(self, envelope):
                    from habitloop_common.eventbus import DeliveryError

                    raise DeliveryError("consumer unavailable")

            from habitloop_common.outbox_relay import OutboxRelay

            OutboxRelay(
                dbs["relay"],
                "activity",
                Down(),
                clock,
                max_attempts=50,
                on_watermark=lambda w: transport.record_watermark("activity", w),
            ).run_once()
            cworker.run_once()

            def progress2():
                return cc.get(
                    f"/api/challenge/v1/challenges/{challenge}/progress", headers=late
                ).json()

            held = progress2()["finalized"]
            clock.set(clock.now() + timedelta(hours=1))
            arelay.drain()
            cworker.run_once()
            step("B4 finalisation is held back while an Activity event is undelivered, however long, and completes once delivery catches up",
                 held is False and progress2()["progress"] == 1 and progress2()["finalized"] is True and joined2["freeze_at"] == joined["freeze_at"],
                 "no fixed grace period")  # fmt: skip
    finally:
        for d in dbs.values():
            d.dispose()
        with create_engine(url("migrator", "HL_PW_MIGRATOR")).begin() as conn:
            ts = [tenant, owner_tenant, tenant2]
            conn.execute(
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
                "DELETE FROM integration.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM integration.raw_events WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM integration.connections WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            ):
                conn.execute(text(sql), {"t": ts})
    step("B5 throw-away tenant data removed", True)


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
