"""Native demonstration of the Challenge Service and the local event pipeline (Phase 3C).

Part A: live HTTP against the RUNNING User, Activity and Challenge services (real tokens, real clock). Events travel
        Activity outbox -> local relay -> Challenge inbox -> worker -> ledger via ``events.ps1 once`` (real processes).
Part B: the same pipeline in-process with an injected clock (late correction, completion, freeze) using throw-away
        tenants and a throw-away key pair that are removed afterwards.

Prints outcomes and aggregate evidence only: no passwords, tokens or key material. Local only; no AWS.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
SECRETS = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop" / "secrets"
USER = os.environ.get("HL_DEMO_USER_URL", "http://127.0.0.1:8001") + "/api/user/v1"
ACT = os.environ.get("HL_DEMO_ACTIVITY_URL", "http://127.0.0.1:8002") + "/api/activity/v1"
CH_ROOT = os.environ.get("HL_DEMO_CHALLENGE_URL", "http://127.0.0.1:8003")
CH = CH_ROOT + "/api/challenge/v1"
PORT = os.environ.get("HL_PG_PORT", "54329")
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


def engine(role: str, key: str):
    return create_engine(
        f"postgresql+psycopg://{role}:{ENV[key]}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"
    )


def pipeline() -> None:
    """Run the real relay and worker processes once (events.ps1 scrubs the environment itself)."""
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-File", str(HERE / "events.ps1"), "once"],
        capture_output=True,
        text=True,
        check=False,
    )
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
    print("== Part A: live services, real tokens, real clock, real relay and worker processes ==")
    http = httpx.Client(timeout=30)
    tag = secrets.token_hex(3)

    def pw():
        return "Demo-" + secrets.token_urlsafe(18)

    def register(email, body):
        password = pw()
        r = http.post(
            f"{USER}/auth/register",
            json={
                "email": email,
                "password": password,
                "display_name": body.pop("display_name"),
                "timezone": "UTC",
                "tenant": body,
            },
        )
        assert r.status_code == 201, r.text
        t = http.post(f"{USER}/auth/login", json={"email": email, "password": password}).json()[
            "access_token"
        ]
        return {"Authorization": f"Bearer {t}"}, http.get(
            f"{USER}/users/me", headers={"Authorization": f"Bearer {t}"}
        ).json()

    a1, a1me = register(
        f"ch-{tag}-a1@example.test",
        {"mode": "create", "name": f"Demo A {tag}", "display_name": "Ada A"},
    )
    invite = http.post(f"{USER}/tenants/me/invites", headers=a1).json()["token"]
    a2, a2me = register(
        f"ch-{tag}-a2@example.test",
        {"mode": "join", "invite_token": invite, "display_name": "Alan A"},
    )
    invite = http.post(f"{USER}/tenants/me/invites", headers=a1).json()["token"]
    a3, _a3me = register(
        f"ch-{tag}-a3@example.test",
        {"mode": "join", "invite_token": invite, "display_name": "Alex A"},
    )
    b1, b1me = register(
        f"ch-{tag}-b1@example.test",
        {"mode": "create", "name": f"Demo B {tag}", "display_name": "Bea B"},
    )
    step(
        "1  users registered in two different tenants (tokens issued by the User Service, never printed)",
        a1me["tenant_id"] == a2me["tenant_id"] != b1me["tenant_id"],
        "tenant A: 3 users, tenant B: 1 user",
    )

    def habit(headers, tz):
        r = http.post(
            f"{ACT}/habits",
            headers=headers,
            json={"name": "Move", "target_value": "1", "schedule": sched(timezone=tz)},
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    h_b1, h_a2 = habit(b1, "Asia/Tokyo"), habit(a2, "Europe/Berlin")
    step("2  eligible habits created through Activity", True, "daily, target 1")

    today = datetime.now(UTC).date()
    r = http.post(
        f"{CH}/challenges",
        headers=a1,
        json={
            "name": f"Public run {tag}",
            "visibility": "PUBLIC",
            "target_value": 2,
            "starts_on": today.isoformat(),
            "ends_on": (today + timedelta(days=9)).isoformat(),
        },
    )
    public = r.json()
    step(
        "3  public challenge created (tenant A)",
        r.status_code == 201
        and public["visibility"] == "PUBLIC"
        and "tenant" not in json.dumps(public).lower(),
    )
    found = http.get(f"{CH}/challenges?scope=public", headers=b1).json()
    r = http.post(f"{CH}/challenges/{public['id']}/join", headers=b1, json={"habit_id": h_b1})
    step(
        "4  tenant B discovers the public challenge and joins with its own habit (validated through Activity)",
        public["id"] in [c["id"] for c in found] and r.status_code == 201,
        f"freeze_at {r.json().get('freeze_at', '')[:16]}",
    )
    step(
        "5  a habit that is not yours is refused",
        http.post(
            f"{CH}/challenges/{public['id']}/join", headers=a3, json={"habit_id": h_b1}
        ).status_code
        == 404,
    )
    http.post(f"{CH}/challenges/{public['id']}/join", headers=a2, json={"habit_id": h_a2})

    done = http.post(
        f"{ACT}/habits/{h_b1}/logs", headers={**b1, "Idempotency-Key": f"demo-{tag}-1"}, json={}
    )
    step(
        "6  activity completed through Activity Service",
        done.status_code == 201 and done.json()["transition"] == "COMPLETED",
    )
    with engine("migrator", "HL_PW_MIGRATOR").connect() as conn:
        pending = conn.execute(
            text(
                "SELECT count(*) FROM activity.outbox WHERE tenant_id = :t AND event_type = 'activity.occurrence.completed' AND published_at IS NULL"
            ),
            {"t": b1me["tenant_id"]},
        ).scalar_one()
    step(
        "7  the committed outbox record exists and is not delivered yet; progress is still 0",
        pending == 1
        and http.get(f"{CH}/challenges/{public['id']}/progress", headers=b1).json()["progress"]
        == 0,
    )
    pipeline()
    prog = http.get(f"{CH}/challenges/{public['id']}/progress", headers=b1).json()
    with engine("migrator", "HL_PW_MIGRATOR").connect() as conn:
        row = conn.execute(
            text(
                "SELECT transport, published_at IS NOT NULL FROM activity.outbox WHERE tenant_id = :t AND event_type = 'activity.occurrence.completed'"
            ),
            {"t": b1me["tenant_id"]},
        ).one()
    step(
        "8  relay delivered it to the Challenge inbox (local transport, NOT AWS) and the worker committed the ledger",
        prog["progress"] == 1
        and prog["entries"][0]["reason"] == "COUNTED"
        and row[0] in ("local-inbox", "local-fanout")
        and row[1] is True,
        "progress 1/2",
    )

    with engine("migrator", "HL_PW_MIGRATOR").begin() as conn:
        conn.execute(
            text(
                "UPDATE activity.outbox SET published_at = NULL, transport = NULL WHERE tenant_id = :t"
            ),
            {"t": b1me["tenant_id"]},
        )
    pipeline()
    with engine("migrator", "HL_PW_MIGRATOR").connect() as conn:
        n = conn.execute(
            text(
                "SELECT count(*) FROM challenge.inbox WHERE tenant_id = :t AND event_type = 'activity.occurrence.completed'"
            ),
            {"t": b1me["tenant_id"]},
        ).scalar_one()
    step(
        "9  replaying the same event adds no credit and no second inbox row",
        http.get(f"{CH}/challenges/{public['id']}/progress", headers=b1).json()["progress"] == 1
        and n == 1,
    )

    private = http.post(
        f"{CH}/challenges",
        headers=a1,
        json={
            "name": f"Private {tag}",
            "visibility": "PRIVATE",
            "target_value": 1,
            "starts_on": today.isoformat(),
            "ends_on": (today + timedelta(days=9)).isoformat(),
        },
    ).json()
    inv = http.post(
        f"{CH}/challenges/{private['id']}/invitations",
        headers=a1,
        json={"invitee_user_id": a2me["id"]},
    )
    accepted = http.post(
        f"{CH}/invitations/{inv.json()['id']}/accept", headers=a2, json={"habit_id": h_a2}
    )
    me_after = http.get(f"{USER}/users/me", headers=a2).json()
    step(
        "10 private challenge: authorised invitation accepted; tenant membership unchanged",
        inv.status_code == 201
        and accepted.json()["result"] == "ACCEPTED"
        and me_after["tenant_id"] == a2me["tenant_id"],
    )
    denied = [http.get(f"{CH}/challenges/{private['id']}", headers=h).status_code for h in (b1, a3)]
    step(
        "11 unauthorised private access is denied as 'not found' (other tenant, and same-tenant colleague without invitation)",
        denied == [404, 404],
    )

    board = http.get(f"{CH}/challenges/{public['id']}/leaderboard", headers=a3).json()
    blob = json.dumps(board)
    step(
        "12 public leaderboard shows only alias, progress and rank (no ids, e-mails or habits)",
        all(set(e) == {"rank", "alias", "progress", "is_me"} for e in board)
        and all(s not in blob for s in (b1me["tenant_id"], b1me["id"], "@example.test", h_b1)),
        f"{[(e['rank'], e['alias'], e['progress']) for e in board]}",
    )

    for hid_headers, hid in ((b1, h_b1), (a2, h_a2)):
        http.post(f"{ACT}/habits/{hid}/archive", headers=hid_headers)
    for cid in (public["id"], private["id"]):
        http.post(f"{CH}/challenges/{cid}/cancel", headers=a1)


# --------------------------------------------------------------------------------------- Part B
def part_b() -> None:
    print("\n== Part B: injected clock (late correction, completion, freeze) ==")
    from habitloop_common.testing import generate_es256_keypair, sign_test_token

    private, public = generate_es256_keypair()
    os.environ.update(
        {
            "HL_DB_URL": f"postgresql+psycopg://svc_activity:{ENV['HL_PW_SVC_ACTIVITY']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}",
            "HL_JWT_PUBLIC_KEY_PEM": public,
        }
    )
    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from habitloop_common.eventbus import PostgresInboxTransport
    from hl_activity.main import create_app as activity_app
    from hl_activity.maintenance import close_overdue
    from hl_activity.relay import Relay
    from hl_challenge.main import create_app as challenge_app
    from hl_challenge.upstream import HabitInfo
    from hl_challenge.worker import Worker

    clock = FakeClock(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    os.environ["HL_DB_URL"] = (
        f"postgresql+psycopg://svc_challenge:{ENV['HL_PW_SVC_CHALLENGE']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"
    )
    chl = challenge_app()
    chl.state.clock = clock
    svc = chl.state.challenge_service
    svc._clock = clock
    tenant, user = str(uuid.uuid4()), str(uuid.uuid4())
    owner_tenant, owner = str(uuid.uuid4()), str(uuid.uuid4())

    def tok(t, u):
        return {
            "Authorization": "Bearer "
            + sign_test_token(private, user_id=u, tenant_id=t, role="MEMBER")
        }

    me, boss = tok(tenant, user), tok(owner_tenant, owner)
    base_a, base_c = ACT.replace("http://127.0.0.1:8002", ""), CH.replace(CH_ROOT, "")
    relay_db = Database(
        f"postgresql+psycopg://svc_relay:{ENV['HL_PW_SVC_RELAY']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}",
        "activity.habits",
    )
    worker_db = Database(
        f"postgresql+psycopg://svc_challenge_worker:{ENV['HL_PW_SVC_CHALLENGE_WORKER']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}",
        "challenge.challenges",
    )
    sched_db = Database(
        f"postgresql+psycopg://svc_scheduler:{ENV['HL_PW_SVC_SCHEDULER']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}",
        "activity.habits",
    )
    transport = PostgresInboxTransport(relay_db, "challenge.enqueue_event", clock)
    relay = Relay(
        relay_db, transport, clock, on_watermark=lambda w: transport.record_watermark("activity", w)
    )
    worker = Worker(worker_db, clock)

    try:
        with (
            TestClient(act, raise_server_exceptions=False) as ac,
            TestClient(chl, raise_server_exceptions=False) as cc,
        ):

            class Up:
                def habit(self, token, habit_id):
                    r = ac.get(
                        f"{base_a}/habits/{habit_id}", headers={"Authorization": f"Bearer {token}"}
                    )
                    return (
                        None
                        if r.status_code == 404
                        else HabitInfo(
                            uuid.UUID(r.json()["id"]),
                            r.json()["schedule"]["timezone"],
                            r.json()["status"],
                        )
                    )

                def alias(self, token):
                    return "Demo Runner"

            svc._upstream = Up()
            h = ac.post(
                f"{base_a}/habits",
                json={"name": "Move", "target_value": "1", "schedule": sched()},
                headers=me,
            ).json()["id"]
            ch = cc.post(
                f"{base_c}/challenges",
                json={
                    "name": "Controlled",
                    "visibility": "PUBLIC",
                    "target_value": 1,
                    "starts_on": "2026-12-05",
                    "ends_on": "2026-12-10",
                },
                headers=boss,
            ).json()["id"]
            joined = cc.post(
                f"{base_c}/challenges/{ch}/join", json={"habit_id": h}, headers=me
            ).json()

            def progress():
                return cc.get(f"{base_c}/challenges/{ch}/progress", headers=me).json()

            def flush():
                return (relay.drain(), worker.run_once())

            clock.set(
                datetime(2026, 12, 6, 0, 30, tzinfo=UTC)
            )  # 01:30 Berlin on 6 Dec: the day has closed
            close_overdue(sched_db, clock)
            flush()
            p = progress()
            step(
                "13 an occurrence missed after midnight gives no credit",
                p["progress"] == 0 and [e["status"] for e in p["entries"]] == ["MISSED"],
            )
            clock.set(datetime(2026, 12, 6, 12, 0, tzinfo=UTC))
            r = ac.post(
                f"{base_a}/habits/{h}/logs",
                json={"logged_at": "2026-12-05T20:00:00Z"},
                headers={**me, "Idempotency-Key": "partb-late-0001"},
            )
            flush()
            p = progress()
            step(
                "14 a valid late correction (inside the 24h window) is delivered and raises progress",
                r.json()["transition"] == "CORRECTED"
                and p["progress"] == 1
                and p["entries"][0]["state_version"] == 3,
            )
            step(
                "15 reaching the target completes the participation (a challenge status, not an occurrence state)",
                p["status"] == "COMPLETED",
            )
            freeze = datetime.fromisoformat(joined["freeze_at"].replace("Z", "+00:00"))
            clock.set(freeze - timedelta(minutes=1))
            flush()
            before = progress()["finalized"]
            clock.set(freeze + timedelta(minutes=1))
            flush()  # the relay reports that everything older than "now" has been delivered
            step(
                "16 progress freezes only after the correction deadline AND the delivery watermark has passed it (no fixed delay)",
                before is False and progress()["finalized"] is True,
                f"freeze_at {joined['freeze_at'][:16]}",
            )
    finally:
        for d in (relay_db, worker_db, sched_db):
            d.dispose()
        with engine("migrator", "HL_PW_MIGRATOR").begin() as conn:
            ts = [tenant, owner_tenant]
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
                "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
                "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))",
            ):
                conn.execute(text(sql), {"t": ts})
    step("17 throw-away tenant data removed", True)


def url_migrator() -> str:
    return f"postgresql+psycopg://migrator:{ENV['HL_PW_MIGRATOR']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"


def reset_watermark() -> None:
    """The Activity delivery watermark is ONE monotone row. Injected clocks (Part B) must neither inherit nor leave a future value."""
    with create_engine(url_migrator()).begin() as conn_:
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
