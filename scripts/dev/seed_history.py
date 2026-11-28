"""Seed SYNTHETIC historical activity for the frontend demonstration (Phase 4). Local only; no AWS.

Why: Recommendation rules need >= 14 closed / >= 8 DONE occurrences under the current schedule version inside a
28-day window, and the cohort insight needs >= 3 contributing users. Occurrences cannot be created for the past through
the public API with the real clock, so this reuses the Phase 3F controlled mechanism: the Activity Service runs
IN-PROCESS with an INJECTED clock against the same PostgreSQL roles. Everything is created through the PUBLIC Activity
HTTP API (create habit, one log per day at a chosen local time, days left unlogged close as MISSED). The host clock is
never changed, nothing is inserted into any table by hand, and no recommendation is created here: the running
Recommendation Service produces it later from the real Analytics projection (the normal event pipeline delivers these
events to Analytics; run it with `stack.ps1 up` / `events.ps1`).

The target user is an EXISTING account (typically registered through the web UI):
    HL_DEMO_EMAIL / HL_DEMO_PASSWORD  (environment only; never printed, never stored)

Run it through `scripts/dev/seed_history.ps1` (it pauses the occurrence scheduler while seeding so the real-clock
scheduler cannot close the injected-clock days, then resumes it).

Output: one final line `SEED_SUMMARY {json}` (ids and counts only; other lines are service logs). No passwords, tokens or keys are printed.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from habitloop_common.db_iam import attach_iam_auth, iam_auth_enabled
from sqlalchemy import create_engine, text

USER_API = os.environ.get("HL_USER_API", "http://127.0.0.1:8001/api/user/v1")
PORT = os.environ.get("HL_PG_PORT", "54329")
PG_HOST = os.environ.get("HL_PG_HOST", "127.0.0.1")


def _local_env() -> dict[str, str]:
    """Role passwords: the native secrets file when present (Windows dev), else HL_PW_* from the environment (Linux/CI)."""
    local = os.environ.get("LOCALAPPDATA")
    f = Path(local) / "NAGP-AWS" / "habitloop" / "secrets" / "local.env" if local else None
    if f is not None and f.is_file():
        return {
            k.strip(): v.strip()
            for k, _, v in (
                ln.partition("=")
                for ln in f.read_text(encoding="utf-8").splitlines()
                if "=" in ln and not ln.startswith("#")
            )
        }
    return {k: v for k, v in os.environ.items() if k.startswith("HL_PW_")}


ENV = _local_env()


def db_url(role: str, key: str) -> str:
    db = os.environ.get("HL_DB_NAME", "habitloop")
    if iam_auth_enabled():  # cloud: no stored password, every connection signs an RDS IAM token
        return f"postgresql+psycopg://{role}@{PG_HOST}:{PORT}/{db}"
    return f"postgresql+psycopg://{role}:{ENV[key]}@{PG_HOST}:{PORT}/{db}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--habit-name", default="Evening walk")
    ap.add_argument(
        "--hour",
        type=float,
        default=18.5,
        help="local time of day of each completion (18.5 = 18:30)",
    )
    ap.add_argument("--days", type=int, default=28)
    ap.add_argument("--unit", default="minutes")
    ap.add_argument("--target", default="30")
    ap.add_argument("--window-start", default="07:00")
    ap.add_argument("--window-end", default="21:00")
    ap.add_argument("--timezone", default="Europe/Berlin")
    ap.add_argument(
        "--missed-every",
        type=int,
        default=9,
        help="leave every Nth day unlogged (it closes MISSED); 0 = none",
    )
    ap.add_argument(
        "--colleagues",
        type=int,
        default=3,
        help="extra synthetic members of the user's tenant (cohort demo)",
    )
    args = ap.parse_args()

    email, password = os.environ.get("HL_DEMO_EMAIL"), os.environ.get("HL_DEMO_PASSWORD")
    if not email or not password:
        print("HL_DEMO_EMAIL and HL_DEMO_PASSWORD must be set in the environment", file=sys.stderr)
        return 2

    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from habitloop_common.testing import generate_es256_keypair, sign_test_token
    from hl_activity.main import create_app as activity_app
    from hl_activity.maintenance import close_overdue, materialize_all

    http = httpx.Client(
        timeout=30, verify=os.environ.get("HL_API_CA") or True
    )  # cloud: pinned project CA

    def login(e: str, p: str) -> tuple[dict[str, str], dict[str, Any]]:
        r = http.post(f"{USER_API}/auth/login", json={"email": e, "password": p})
        if r.status_code != 200:
            raise SystemExit(
                f"login failed ({r.status_code}); is the User Service running and the account registered?"
            )
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        return h, http.get(f"{USER_API}/users/me", headers=h).json()

    admin_h, me = login(email, password)
    tenant, user = me["tenant_id"], me["id"]

    # Guard: the account was authenticated by the RUNNING User Service; the history must be written to the database that service
    # uses. If the tenant is unknown to the database selected here, a seeder pointed at the wrong database would otherwise
    # write orphan rows there (this happened once in Phase 5), so refuse before writing anything.
    guard = create_engine(db_url("migrator", "HL_PW_MIGRATOR"))
    if iam_auth_enabled():
        attach_iam_auth(guard, region=os.environ.get("AWS_REGION", "us-east-1"))
    with guard.connect() as gc:
        known = gc.execute(text("SELECT 1 FROM users.tenants WHERE id = :t"), {"t": tenant}).first()
    guard.dispose()
    if known is None:
        db = os.environ.get("HL_DB_NAME", "habitloop")
        print(
            f"refusing: the tenant of this account is not in database '{db}'. Set HL_DB_NAME to the database "
            "the running stack uses (stack.ps1 up -Native uses habitloop_native).",
            file=sys.stderr,
        )
        return 2

    # Optional synthetic colleagues in the SAME tenant (through the real invitation flow) for the cohort demonstration.
    people: list[tuple[str, str]] = [(tenant, user)]
    if me["role"] == "TENANT_ADMIN":
        existing = len(http.get(f"{USER_API}/tenants/me/members", headers=admin_h).json())
        for i in range(max(0, args.colleagues - (existing - 1))):
            inv = http.post(f"{USER_API}/tenants/me/invites", headers=admin_h).json()
            pw = "Seed-" + secrets.token_urlsafe(
                18
            )  # unreachable synthetic account: password is discarded
            reg = http.post(
                f"{USER_API}/auth/register",
                json={
                    "email": f"seed-{uuid.uuid4().hex[:8]}@example.test",
                    "password": pw,
                    "display_name": f"Synthetic {i + 1}",
                    "timezone": args.timezone,
                    "tenant": {"mode": "join", "invite_token": inv["token"]},
                },
            )
            if reg.status_code == 201:
                people.append((tenant, reg.json()["user"]["id"]))
        members = http.get(f"{USER_API}/tenants/me/members", headers=admin_h).json()
        people = [(tenant, m["id"]) for m in members]

    tz = ZoneInfo(args.timezone)
    now_real = datetime.now(UTC)
    today_local = now_real.astimezone(tz).date()
    first = today_local - timedelta(days=args.days)  # window = [today-28, today-1]

    private, public = generate_es256_keypair()
    clock = FakeClock(
        datetime.combine(first, datetime.min.time(), tzinfo=tz).astimezone(UTC) + timedelta(hours=5)
    )
    os.environ.update(
        {"HL_JWT_PUBLIC_KEY_PEM": public, "HL_DB_URL": db_url("svc_activity", "HL_PW_SVC_ACTIVITY")}
    )
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    sched_db = Database(
        db_url("svc_scheduler", "HL_PW_SVC_SCHEDULER"),
        "activity.habits",
        pool_size=2,
        max_overflow=1,
    )

    def auth_for(t: str, u: str) -> dict[str, str]:
        return {
            "Authorization": "Bearer "
            + sign_test_token(private, user_id=u, tenant_id=t, role="MEMBER")
        }

    def local_instant(day: date, hour: float) -> datetime:
        h, m = divmod(round(hour * 60), 60)
        return datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(UTC)

    summary: dict[str, Any] = {
        "first_day": first.isoformat(),
        "last_day": (today_local - timedelta(days=1)).isoformat(),
        "habits": [],
    }
    try:
        with TestClient(act, raise_server_exceptions=False) as ac:

            def build(
                t: str, u: str, name: str, days: int, hour: float, missed_every: int, **sched: Any
            ) -> dict[str, Any]:
                auth = auth_for(t, u)
                start = today_local - timedelta(days=days)
                clock.set(local_instant(start, 0) + timedelta(hours=5))
                r = ac.post(
                    "/api/activity/v1/habits",
                    headers=auth,
                    json={
                        "name": name,
                        "unit": args.unit,
                        "target_value": args.target,
                        "schedule": {
                            "frequency": "DAILY",
                            "window_start": args.window_start,
                            "window_end": args.window_end,
                            "timezone": args.timezone,
                            **sched,
                        },
                    },
                )
                assert r.status_code == 201, r.text
                habit = str(r.json()["id"])
                done = missed = 0
                for i in range(days):
                    day = start + timedelta(days=i)
                    clock.set(local_instant(day, 6))
                    materialize_all(sched_db, clock)
                    if missed_every and i % missed_every == missed_every - 1:
                        missed += 1
                        continue
                    when = local_instant(day, hour)
                    clock.set(when + timedelta(minutes=5))
                    lr = ac.post(
                        f"/api/activity/v1/habits/{habit}/logs",
                        headers={**auth, "Idempotency-Key": uuid.uuid4().hex},
                        json={"logged_at": when.isoformat(), "value": args.target},
                    )
                    assert lr.status_code == 201, lr.text
                    done += 1
                return {
                    "habit_id": habit,
                    "name": name,
                    "user": u,
                    "logged_days": done,
                    "unlogged_days": missed,
                }

            # The target user: the full recommendation-eligible history.
            summary["habits"].append(
                build(tenant, user, args.habit_name, args.days, args.hour, args.missed_every)
            )
            # Colleagues: a shorter, simple history so the tenant cohort has >= 3 contributing users.
            for t, u in people:
                if u != user:
                    summary["habits"].append(
                        build(t, u, "Daily reading", min(10, args.days), 8.0, 0)
                    )

            # Close everything that is overdue in REAL time (host clock untouched; the injected clock is set to "now").
            clock.set(datetime.now(UTC))
            summary["closed_at_real_now"] = int(close_overdue(sched_db, clock))
    finally:
        sched_db.dispose()
    summary["people"] = len(people)
    print(
        "SEED_SUMMARY " + json.dumps(summary), flush=True
    )  # one line: the in-process services also log JSON to stdout
    return 0


if __name__ == "__main__":
    sys.exit(main())
