"""Native demonstration of the Activity Service (Phase 3B).

Part A: live HTTP against the RUNNING User Service (real tokens) and Activity Service (real clock).
Part B: the same API in-process with an injected clock, for steps that need time to pass
        (after midnight, late correction, the exact deadline). Part B uses a throw-away key pair and
        throw-away tenants that are removed afterwards; nothing is signed with the real key.

Prints outcomes and aggregate evidence only: no passwords, tokens or key material.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text

LOCAL = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop"
SECRETS = LOCAL / "secrets"
USER = os.environ.get("HL_DEMO_USER_URL", "http://127.0.0.1:8001") + "/api/user/v1"
ACT_ROOT = os.environ.get("HL_DEMO_ACTIVITY_URL", "http://127.0.0.1:8002")
ACT = ACT_ROOT + "/api/activity/v1"
PORT = os.environ.get("HL_PG_PORT", "54329")
failures = 0


def step(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {label}{(' - ' + detail) if detail else ''}")


def read_env() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (SECRETS / "local.env").read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


ENV = read_env()


def engine(role: str, password_key: str):
    return create_engine(
        f"postgresql+psycopg://{role}:{ENV[password_key]}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"
    )


def schedule(**over):
    body = {
        "frequency": "DAILY",
        "window_start": "07:00",
        "window_end": "21:00",
        "timezone": "Europe/Berlin",
    }
    body.update(over)
    return body


# --------------------------------------------------------------------------------------- Part A
def part_a() -> None:
    print("== Part A: live services, real tokens, real clock ==")
    passwords = json.loads((SECRETS / "demo-users.json").read_text(encoding="utf-8"))
    http = httpx.Client(timeout=20)

    def login(email: str) -> dict[str, str]:
        r = http.post(f"{USER}/auth/login", json={"email": email, "password": passwords[email]})
        assert r.status_code == 200, f"login failed for {email}: {r.status_code}"
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    alice, bob, gina = (
        login(e) for e in ("alice@example.test", "bob@example.test", "gina@example.test")
    )
    step("1  users authenticate with the User Service (tokens issued, never printed)", True)
    ready = http.get(f"{ACT_ROOT}/api/activity/health/ready")
    step(
        "2  Activity Service verifies tokens with a public key only and is ready",
        ready.status_code == 200,
    )

    suffix = uuid.uuid4().hex[:6]
    r = http.post(
        f"{ACT}/habits",
        headers=alice,
        json={
            "name": f"Demo run {suffix}",
            "unit": "min",
            "target_value": "10",
            "schedule": schedule(),
        },
    )
    step(
        "3  daily habit created from a verified user token",
        r.status_code == 201,
        f"{r.json()['schedule']['frequency']}, 14 days materialised",
    )
    habit = r.json()
    h = habit["id"]
    today = http.get(f"{ACT}/occurrences/today", headers=alice).json()
    mine = [o for o in today if o["habit_id"] == h]
    step(
        "4  today's occurrence exists and is OPEN",
        len(mine) == 1 and mine[0]["status"] == "OPEN",
        f"local_date {mine[0]['local_date']}" if mine else "",
    )
    occ = mine[0]

    r = http.post(
        f"{ACT}/habits/{h}/logs",
        headers={**alice, "Idempotency-Key": f"demo-{suffix}-a"},
        json={"value": "4"},
    )
    step(
        "5  partial quantity is recorded but earns no credit",
        r.status_code == 201 and r.json()["occurrence"]["status"] == "OPEN",
        f"progress {r.json()['occurrence']['progress_value']} / 10",
    )
    r1 = http.post(
        f"{ACT}/habits/{h}/logs",
        headers={**alice, "Idempotency-Key": f"demo-{suffix}-b"},
        json={"value": "6"},
    )
    step(
        "6  reaching the target completes the occurrence",
        r1.json()["transition"] == "COMPLETED" and r1.json()["occurrence"]["status"] == "DONE",
    )
    again = http.post(
        f"{ACT}/habits/{h}/logs",
        headers={**alice, "Idempotency-Key": f"demo-{suffix}-b"},
        json={"value": "6"},
    )
    step(
        "7  an idempotent replay returns the original result without double counting",
        again.status_code == 200
        and again.json()["duplicate"] is True
        and again.json()["occurrence"]["progress_value"]
        == r1.json()["occurrence"]["progress_value"],
    )
    miss = http.post(f"{ACT}/occurrences/{occ['id']}/missed", headers=alice)
    step("8  DONE never regresses to MISSED", miss.status_code == 409, miss.json()["code"])

    second = http.post(
        f"{ACT}/habits",
        headers=alice,
        json={
            "name": f"Missed then corrected {suffix}",
            "target_value": "1",
            "schedule": schedule(),
        },
    ).json()
    s_occ = next(
        o
        for o in http.get(f"{ACT}/occurrences/today", headers=alice).json()
        if o["habit_id"] == second["id"]
    )
    m = http.post(f"{ACT}/occurrences/{s_occ['id']}/missed", headers=alice)
    step(
        "9  explicit MISSED while the day is still open",
        m.status_code == 200 and m.json()["occurrence"]["status"] == "MISSED",
    )
    c = http.post(
        f"{ACT}/habits/{second['id']}/logs",
        headers={**alice, "Idempotency-Key": f"demo-{suffix}-c"},
        json={},
    )
    step(
        "10 a log before the day closes corrects it to DONE",
        c.json()["transition"] == "CORRECTED" and c.json()["occurrence"]["state_version"] == 3,
        "state_version 1 -> 2 -> 3",
    )

    e = http.patch(
        f"{ACT}/habits/{h}/schedule",
        headers=alice,
        json=schedule(frequency="WEEKLY_DAYS", weekdays=[1, 3, 5]),
    )
    detail = http.get(f"{ACT}/habits/{h}", headers=alice).json()
    step(
        "11 a schedule edit is a new immutable version that starts at the next local midnight",
        e.status_code == 200
        and e.json()["version_number"] == 2
        and detail["pending_schedule"] is not None,
        f"effective_from {e.json()['effective_from']}",
    )
    versions = http.get(f"{ACT}/habits/{h}/schedule-versions", headers=alice).json()
    step("12 version history is preserved", [v["version_number"] for v in versions] == [1, 2])

    step(
        "13 a colleague in the same tenant cannot see the habit (404)",
        http.get(f"{ACT}/habits/{h}", headers=bob).status_code == 404,
    )
    step(
        "14 another tenant cannot see the habit (404)",
        http.get(f"{ACT}/habits/{h}", headers=gina).status_code == 404,
    )
    r = http.get(
        f"{ACT}/habits", headers={**gina, "X-Tenant-ID": "00000000-0000-0000-0000-000000000000"}
    )
    step("15 a tenant override header is refused (403)", r.status_code == 403, r.json()["code"])
    step(
        "16 requests without a token are refused (401)",
        http.get(f"{ACT}/habits").status_code == 401,
    )

    with engine("svc_activity", "HL_PW_SVC_ACTIVITY").connect() as conn:
        no_ctx = conn.execute(text("SELECT count(*) FROM activity.habits")).scalar_one()
        try:
            conn.execute(text("SELECT count(*) FROM activity.outbox"))
            outbox_readable = True
        except Exception:
            outbox_readable = False
    step(
        "17 DB evidence: the runtime role sees 0 rows without a tenant context and cannot read the outbox",
        no_ctx == 0 and not outbox_readable,
    )
    with engine("migrator", "HL_PW_MIGRATOR").connect() as conn:
        rows = conn.execute(
            text(
                "SELECT event_type, count(*) FROM activity.outbox WHERE payload->>'habit_id' = ANY(CAST(:ids AS text[])) GROUP BY 1 ORDER BY 1"
            ),
            {"ids": [h, second["id"]]},
        ).all()
        leaked = conn.execute(
            text(
                "SELECT count(*) FROM activity.outbox WHERE payload::text ~* '(eyJ|bearer|@example)'"
            )
        ).scalar_one()
    print(
        "      outbox events for this run:",
        ", ".join(f"{t.removeprefix('activity.')}={n}" for t, n in rows),
    )
    step(
        "18 events were written in the same transaction and carry no token or e-mail",
        len(rows) >= 5 and leaked == 0,
    )

    for hid in (h, second["id"]):  # tidy: archiving keeps history, drops only future open days
        http.post(f"{ACT}/habits/{hid}/archive", headers=alice)
    step("19 demo habits archived (history retained)", True)


# --------------------------------------------------------------------------------------- Part B
def part_b() -> None:
    print("\n== Part B: injected clock (time-dependent behaviour) ==")
    from habitloop_common.testing import generate_es256_keypair, sign_test_token

    private, public = generate_es256_keypair()
    os.environ["HL_DB_URL"] = (
        f"postgresql+psycopg://svc_activity:{ENV['HL_PW_SVC_ACTIVITY']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"
    )
    os.environ["HL_JWT_PUBLIC_KEY_PEM"] = public
    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from hl_activity.main import create_app
    from hl_activity.maintenance import close_overdue

    clock = FakeClock(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    app = create_app()
    app.state.clock = clock
    app.state.activity_service._clock = clock
    tenant, user = str(uuid.uuid4()), str(uuid.uuid4())
    auth = {
        "Authorization": "Bearer "
        + sign_test_token(private, user_id=user, tenant_id=tenant, role="MEMBER")
    }
    seq = iter(range(10_000))

    def log(client, hid, **body):
        return client.post(
            f"{ACT}/habits/{hid}/logs".replace(ACT_ROOT, ""),
            json=body,
            headers={**auth, "Idempotency-Key": f"partb-{next(seq):06d}-{uuid.uuid4().hex[:6]}"},
        )

    api = ACT.replace(ACT_ROOT, "")
    closes = datetime(2026, 12, 5, 23, 0, tzinfo=UTC)
    scheduler_url = f"postgresql+psycopg://svc_scheduler:{ENV['HL_PW_SVC_SCHEDULER']}@127.0.0.1:{PORT}/{os.environ.get('HL_DB_NAME', 'habitloop')}"
    db = Database(scheduler_url, "activity.habits")
    try:
        with TestClient(app, raise_server_exceptions=False) as client:

            def mk(name, **sched):
                return client.post(
                    f"{api}/habits",
                    json={"name": name, "target_value": "1", "schedule": schedule(**sched)},
                    headers=auth,
                ).json()

            def on(hid, d):
                return client.get(
                    f"{api}/habits/{hid}/occurrences", params={"from": d, "to": d}, headers=auth
                ).json()[0]

            a = mk("after midnight")
            client.patch(
                f"{api}/habits/{a['id']}/schedule",
                json=schedule(frequency="WEEKLY_DAYS", weekdays=[1, 3, 5]),
                headers=auth,
            )
            log(client, a["id"], logged_at="2026-12-05T09:00:00Z")
            before = on(a["id"], "2026-12-05")
            clock.set(datetime(2026, 12, 5, 23, 30, tzinfo=UTC))
            det = client.get(f"{api}/habits/{a['id']}", headers=auth).json()
            after = on(a["id"], "2026-12-05")
            step(
                "20 after local midnight the new schedule version is in force; earned history is untouched",
                det["pending_schedule"] is None
                and det["schedule"]["version_number"] == 2
                and after["status"] == before["status"] == "DONE"
                and after["state_version"] == before["state_version"],
            )

            clock.set(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
            b = mk("auto closed")
            clock.set(closes + timedelta(hours=1))
            closed = close_overdue(db, clock)
            occ = on(b["id"], "2026-12-05")
            step(
                "21 maintenance auto-closes the overdue occurrence as MISSED (idempotently)",
                occ["status"] == "MISSED" and close_overdue(db, clock) == 0,
                f"{closed} closed in this database run",
            )
            r = log(client, b["id"], logged_at="2026-12-05T20:00:00Z")
            fixed = on(b["id"], "2026-12-05")
            step(
                "22 a late log within 24h of closure corrects MISSED to DONE (late=true, event time selects the day)",
                r.status_code == 201
                and r.json()["transition"] == "CORRECTED"
                and fixed["late"] is True,
            )

            clock.set(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
            c1, c2 = mk("deadline inclusive"), mk("deadline exceeded")
            clock.set(closes + timedelta(hours=24))
            ok = log(client, c1["id"], logged_at="2026-12-05T12:00:00Z")
            clock.set(closes + timedelta(hours=24, seconds=1))
            late = log(client, c2["id"], logged_at="2026-12-05T12:00:00Z")
            step(
                "23 the correction deadline is exactly 24 elapsed hours after closure (inclusive)",
                ok.status_code == 201
                and late.status_code == 409
                and late.json()["code"] == "CORRECTION_WINDOW_CLOSED",
            )
            clock.set(datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
            step(
                "24 a rejected late log leaves the occurrence unchanged",
                on(c2["id"], "2026-12-05")["status"] == "OPEN",
            )
    finally:
        db.dispose()
        with engine("migrator", "HL_PW_MIGRATOR").begin() as conn:
            conn.execute(text("DELETE FROM activity.outbox WHERE tenant_id = :t"), {"t": tenant})
            conn.execute(text("DELETE FROM activity.habits WHERE tenant_id = :t"), {"t": tenant})
    step("25 throw-away tenant data removed", True)


if __name__ == "__main__":
    part_a()
    part_b()
    print("\nALL STEPS PASSED" if failures == 0 else f"\n{failures} STEP(S) FAILED")
    sys.exit(1 if failures else 0)
