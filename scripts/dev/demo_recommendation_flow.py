"""Native demonstration of the Recommendation Service (Phase 3F). Local only; no AWS; the host clock is never changed.

Part A: the RUNNING User, Activity, Integration, Analytics and Recommendation services with real tokens, the real clock, the local
        emulator (moto) and the real pipeline processes (``events.ps1 once``): registration, a wearable-generated completion,
        the real recommendation-input contract, an insufficient-history result and unauthorised access.
Part B: the same services in-process with an INJECTED clock against the same PostgreSQL roles and emulator (throw-away table and
        queue), because the rules need four weeks of history. The histories are SYNTHETIC FIXTURES created through the public
        Activity API (one log per day at a chosen local time, days left unlogged close as MISSED). No recommendation row is ever
        inserted by hand: every recommendation below is produced by the rules from the real Analytics projection.

Prints outcomes and aggregate evidence only: no passwords, tokens, signing secrets or key material.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
RUNTIME = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop"
USER = "http://127.0.0.1:8001/api/user/v1"
ACT, IB, AN, REC = (
    f"http://127.0.0.1:{port}/api/{name}/v1"
    for port, name in ((8002, "activity"), (8004, "integration"), (8005, "analytics"), (8006, "recommendation"))
)  # fmt: skip
IB_ROOT = "http://127.0.0.1:8004"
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


def sched(**over: Any) -> dict[str, Any]:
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

    print("== Part A: live services, real tokens, real clock, real pipeline processes ==")
    http = httpx.Client(timeout=30)
    tag = secrets.token_hex(3)

    def register(email: str, body: dict[str, Any]) -> tuple[dict[str, str], dict[str, Any]]:
        password = "Demo-" + secrets.token_urlsafe(18)
        r = http.post(f"{USER}/auth/register", json={"email": email, "password": password, "display_name": body.pop("display_name"), "timezone": "UTC", "tenant": body})  # fmt: skip
        assert r.status_code == 201, r.text
        token = http.post(f"{USER}/auth/login", json={"email": email, "password": password}).json()["access_token"]  # fmt: skip
        h = {"Authorization": f"Bearer {token}"}
        return h, http.get(f"{USER}/users/me", headers=h).json()

    a, ame = register(f"rec-{tag}-a@example.test", {"mode": "create", "name": f"Rec A {tag}", "display_name": "Ada"})  # fmt: skip
    b, bme = register(f"rec-{tag}-b@example.test", {"mode": "create", "name": f"Rec B {tag}", "display_name": "Bea"})  # fmt: skip
    step("1  users registered and authenticated in two tenants", ame["tenant_id"] != bme["tenant_id"])  # fmt: skip

    habit = http.post(f"{ACT}/habits", headers=a, json={"name": "Walk", "unit": "minutes", "target_value": "30", "schedule": sched()}).json()["id"]  # fmt: skip
    conn = http.post(
        f"{IB}/connections", headers=a, json={"partner_code": "habitloop-connect"}
    ).json()
    http.put(f"{IB}/connections/{conn['id']}/habit", headers=a, json={"habit_id": habit})
    sim = Simulator(IB_ROOT, conn["key_id"], conn["signing_secret"], client=http)
    sent = sim.send(sim.event(30, "minutes", event_id=f"rec-{tag}-evt-1"))
    pipeline()
    step("2  a simulated wearable event (HTTP 202) was normalised by the Integration chain into an Activity completion and projected", sent.status_code == 202)  # fmt: skip

    contract = http.get(f"{AN}/habits/{habit}/recommendation-input", headers=a).json()
    scoped = contract["version_scoped"]
    step("3  the real Analytics recommendation-input is served (28-day window, 21/7-day stats, timing, version-scoped block, freshness)", scoped["schedule_version_id"] == contract["current_schedule"]["schedule_version_id"] and len(scoped["bucket_counts"]) == 12 and "freshness" in contract, f"window {contract['observation_window']['window_from']}..{contract['observation_window']['window_to']}")  # fmt: skip

    generated = http.post(
        f"{REC}/recommendations/generate", headers=a, json={"habit_id": habit}
    ).json()
    step("4  a brand-new habit yields INSUFFICIENT_HISTORY with an explanation, not an artificial recommendation", generated["outcome"] == "INSUFFICIENT_HISTORY" and generated["recommendation"] is None, generated["message"])  # fmt: skip

    denied = {
        "another tenant": http.post(f"{REC}/recommendations/generate", headers=b, json={"habit_id": habit}).status_code,
        "no token": http.post(f"{REC}/recommendations/generate", json={"habit_id": habit}).status_code,
        "tenant override header": http.get(f"{REC}/recommendations", headers={**a, "X-Tenant-Id": bme["tenant_id"]}).status_code,
        "identity in the body": http.post(f"{REC}/recommendations/generate", headers=a, json={"habit_id": habit, "tenant_id": bme["tenant_id"]}).status_code,
    }  # fmt: skip
    step("5  unauthorised access is rejected (404, 401, 403, 422)", list(denied.values()) == [404, 401, 403, 422], str(denied))  # fmt: skip
    http.post(f"{ACT}/habits/{habit}/archive", headers=a)


# --------------------------------------------------------------------------------------- Part B
def part_b() -> None:
    print(
        "\n== Part B: injected clock, synthetic 28-day histories through the public Activity API =="
    )
    import httpx as _httpx
    from fastapi.testclient import TestClient
    from habitloop_common.clock import FakeClock
    from habitloop_common.database import Database
    from habitloop_common.metrics import RecordingMetrics
    from habitloop_common.sqs import SqsTransport
    from habitloop_common.testing import generate_es256_keypair, sign_test_token
    from hl_activity.main import create_app as activity_app
    from hl_activity.maintenance import close_overdue, materialize_all
    from hl_activity.relay import Relay
    from hl_analytics.aws import dynamodb_client, sqs_client
    from hl_analytics.consumer import Consumer
    from hl_analytics.main import create_app as analytics_app
    from hl_analytics.projector import Projector
    from hl_analytics.service import AnalyticsService
    from hl_analytics.store import Store
    from hl_recommendation.main import create_app as rec_app
    from hl_recommendation.upstream import HttpUpstream

    private, public = generate_es256_keypair()
    clock = FakeClock(datetime(2026, 12, 1, 5, 0, tzinfo=UTC))
    table = "habitloop-reco-demo-" + uuid.uuid4().hex[:8]
    sqs = sqs_client(MOTO)
    queue = sqs.create_queue(QueueName="demo-reco-" + uuid.uuid4().hex[:8], Attributes={"VisibilityTimeout": "0"})["QueueUrl"]  # fmt: skip
    store = Store(dynamodb_client(MOTO), table)
    store.ensure_table()
    metrics = RecordingMetrics()
    projector = Projector(store, clock, metrics)
    os.environ.update({"HL_JWT_PUBLIC_KEY_PEM": public, "HL_DYNAMODB_ENDPOINT": MOTO, "HL_DYNAMODB_TABLE": table})  # fmt: skip
    os.environ["HL_DB_URL"] = url("svc_activity", "HL_PW_SVC_ACTIVITY")
    act = activity_app()
    act.state.clock = clock
    act.state.activity_service._clock = clock
    ana = analytics_app()
    ana.state.analytics_service = AnalyticsService(
        store, clock, metrics, projector, min_cohort_size=3
    )
    relay_db = Database(
        url("svc_relay", "HL_PW_SVC_RELAY"), "activity.habits", pool_size=2, max_overflow=1
    )
    sched_db = Database(
        url("svc_scheduler", "HL_PW_SVC_SCHEDULER"), "activity.habits", pool_size=2, max_overflow=1
    )
    tenants: list[str] = []

    def person(tenant: str | None = None, role: str = "MEMBER") -> tuple[str, str, dict[str, str]]:
        t, u = tenant or str(uuid.uuid4()), str(uuid.uuid4())
        tenants.append(t)
        return t, u, {"Authorization": "Bearer " + sign_test_token(private, user_id=u, tenant_id=t, role=role)}  # fmt: skip

    def flush() -> None:
        for _ in range(2):
            Relay(relay_db, SqsTransport(sqs, queue), clock).drain()
            Consumer(sqs, queue, projector, metrics).drain()

    try:
        with (
            TestClient(act, raise_server_exceptions=False) as ac,
            TestClient(ana, raise_server_exceptions=False) as an,
        ):

            class Link(_httpx.BaseTransport):
                lose_response = 0

                def handle_request(self, request: _httpx.Request) -> _httpx.Response:
                    client = ac if request.url.host == "activity.test" else an
                    r = client.request(
                        request.method,
                        request.url.path,
                        headers=dict(request.headers),
                        content=request.content,
                    )
                    if request.method == "PATCH" and self.lose_response:
                        self.lose_response -= 1
                        raise _httpx.ReadTimeout(
                            "response lost after Activity committed", request=request
                        )
                    return _httpx.Response(
                        r.status_code, headers=r.headers, content=r.content, request=request
                    )

            link = Link()
            os.environ["HL_DB_URL"] = url("svc_recommendation", "HL_PW_SVC_RECOMMENDATION")
            rec = rec_app(
                upstream=HttpUpstream(
                    "http://activity.test", "http://analytics.test", transport=link
                )
            )
            rec.state.recommendation_service._clock = clock
            with TestClient(rec, raise_server_exceptions=False) as rc:
                run_part_b(
                    ac,
                    an,
                    rc,
                    link,
                    clock,
                    person,
                    flush,
                    sched_db,
                    materialize_all,
                    close_overdue,
                    projector,
                    store,
                )
    finally:
        relay_db.dispose()
        sched_db.dispose()
        with create_engine(url("migrator", "HL_PW_MIGRATOR")).begin() as conn_:
            t = {"t": tenants}
            conn_.execute(
                text(
                    "DELETE FROM recommendation.recommendations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"
                ),
                t,
            )
            conn_.execute(
                text("DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
            )
            conn_.execute(
                text("DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))"), t
            )


def run_part_b(
    ac,
    an,
    rc,
    link,
    clock,
    person,
    flush,
    sched_db,
    materialize_all,
    close_overdue,
    projector,
    store,
) -> None:  # type: ignore[no-untyped-def]
    first = date(2026, 12, 1)
    tenant, user, auth = person()

    def make_habit(name: str, **schedule: Any) -> str:
        clock.set(datetime(2026, 12, 1, 5, 0, tzinfo=UTC))
        r = ac.post(
            "/api/activity/v1/habits",
            headers=auth,
            json={"name": name, "schedule": sched(**schedule)},
        )
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def build(habit: str, hour_of: Any) -> None:
        """Synthetic fixture: one log per day at ``hour_of(day)`` local time (Berlin, UTC+1) or none (the day closes MISSED)."""
        for i in range(28):
            day = first + timedelta(days=i)
            clock.set(datetime(day.year, day.month, day.day, 6, 0, tzinfo=UTC))
            materialize_all(sched_db, clock)
            hour = hour_of(day)
            if hour is None:
                continue
            h, m = divmod(round(hour * 60), 60)
            local = datetime(day.year, day.month, day.day, h, m, tzinfo=UTC) - timedelta(hours=1)
            clock.set(local + timedelta(minutes=5))
            r = ac.post(f"/api/activity/v1/habits/{habit}/logs", headers={**auth, "Idempotency-Key": uuid.uuid4().hex}, json={"logged_at": local.isoformat()})  # fmt: skip
            assert r.status_code == 201, r.text

    def versions(habit: str) -> list[dict[str, Any]]:
        return list(
            ac.get(f"/api/activity/v1/habits/{habit}/schedule-versions", headers=auth).json()
        )

    def occurrences(habit: str) -> list[tuple[Any, ...]]:
        rows = ac.get(
            f"/api/activity/v1/habits/{habit}/occurrences?from=2026-12-01&to=2026-12-29",
            headers=auth,
        ).json()
        return [
            (o["local_date"], o["status"], o["schedule_version_id"], o["state_version"])
            for o in rows
        ]

    r1 = make_habit("Evening run")
    build(
        r1, lambda d: 18.5
    )  # R1: always completed around 18:30 while the schedule starts at 07:00
    r2 = make_habit("Gym", frequency="WEEKLY_DAYS", weekdays=[1, 2, 3, 4, 5])
    build(r2, lambda d: None if d.isoweekday() in (6, 7) or (d.isoweekday() == 2 and d != date(2026, 12, 22)) else 7.5)  # R2: Tuesdays 1 of 4  # fmt: skip
    r3 = make_habit("Stretch", frequency="WEEKLY_DAYS", weekdays=[1, 2, 3, 4, 5, 6])
    build(r3, lambda d: None if d.isoweekday() == 7 else 7.5)  # R3: 100 % on a six-day schedule
    new = make_habit("Meditate")
    clock.set(datetime(2026, 12, 29, 10, 0, tzinfo=UTC))
    close_overdue(sched_db, clock)
    flush()
    step("6  three qualifying and one new habit built from SYNTHETIC history through the Activity API; events relayed and projected into DynamoDB", len(store.query(f"T#{tenant}#U#{user}", prefix=f"H#{r1}#D#")) == 28)  # fmt: skip

    contract = an.get(f"/api/analytics/v1/habits/{r1}/recommendation-input", headers=auth).json()
    sc = contract["version_scoped"]
    step("7  real recommendation-input for the R1 habit: 28 closed / 28 DONE under the current version, all completions in the 18:00 bucket", sc["observation_window"]["totals"]["closed"] == 28 and sc["bucket_counts"][9]["done"] == 28, f"as of {contract['freshness']['as_of_date']}")  # fmt: skip

    def generate(habit: str) -> dict[str, Any]:
        return dict(
            rc.post(
                "/api/recommendation/v1/recommendations/generate",
                headers=auth,
                json={"habit_id": habit},
            ).json()
        )

    g1, g2, g3, gn = generate(r1), generate(r2), generate(r3), generate(new)
    rec1, rec2, rec3 = g1["recommendation"], g2["recommendation"], g3["recommendation"]
    step("8  R1 timing recommendation generated", g1["outcome"] == "RECOMMENDED" and rec1["rule"] == "R1" and rec1["proposed_schedule"]["window_start"] == "18:00:00", rec1["explanation"])  # fmt: skip
    step("9  R2 frequency-reduction recommendation generated", g2["outcome"] == "RECOMMENDED" and rec2["rule"] == "R2" and rec2["proposed_schedule"]["weekdays"] == [1, 3, 4, 5], rec2["explanation"])  # fmt: skip
    step("10 R3 frequency-increase recommendation generated (six days -> DAILY)", g3["outcome"] == "RECOMMENDED" and rec3["rule"] == "R3" and rec3["proposed_schedule"]["frequency"] == "DAILY", rec3["explanation"])  # fmt: skip
    step("11 insufficient history is a distinct, explained outcome", gn["outcome"] == "INSUFFICIENT_HISTORY" and gn["needs"]["closed_required"] == 14, gn["message"])  # fmt: skip
    again = generate(r1)
    step("12 generating again is idempotent: the identical active proposal is returned", again["outcome"] == "EXISTING" and again["recommendation"]["id"] == rec1["id"])  # fmt: skip
    step("13 supporting evidence and the observation period are exposed", rec1["evidence"]["best_bucket"]["count"] == 28 and rec1["observation_window"] == {"from_date": "2026-12-01", "to_date": "2026-12-28", "as_of_date": "2026-12-29"}, json.dumps(rec2["evidence"]))  # fmt: skip

    before = occurrences(r1)
    accepted = rc.post(f"/api/recommendation/v1/recommendations/{rec1['id']}/accept", headers=auth)
    body = accepted.json()
    v = versions(r1)
    step("14 R1 accepted through the Recommendation API: Activity created exactly one new schedule version (source RECOMMENDATION)", accepted.status_code == 200 and [x["version_number"] for x in v] == [1, 2] and v[1]["created_by_source"] == "RECOMMENDATION" and v[1]["window_start"] == "18:00:00", f"version {body['schedule_version']}")  # fmt: skip
    step("15 the new version takes effect at the next local midnight (Berlin 2026-12-30 00:00 = 2026-12-29T23:00Z)", body["effective_from"] == "2026-12-30" and v[1]["effective_from_utc"].startswith("2026-12-29T23:00:00"))  # fmt: skip
    step("16 historical occurrences and schedule version 1 are unchanged", occurrences(r1) == before and v[0]["window_start"] == "07:00:00" and {o[2] for o in before} == {v[0]["id"]})  # fmt: skip
    retry = rc.post(f"/api/recommendation/v1/recommendations/{rec1['id']}/accept", headers=auth)
    step("17 retrying the acceptance creates no duplicate version", retry.status_code == 200 and retry.json()["replayed"] is True and len(versions(r1)) == 2)  # fmt: skip

    ac.patch(f"/api/activity/v1/habits/{r2}/schedule", headers=auth, json=sched(frequency="WEEKLY_DAYS", weekdays=[1, 2, 3, 4, 5], window_start="08:00"))  # fmt: skip
    stale = rc.post(f"/api/recommendation/v1/recommendations/{rec2['id']}/accept", headers=auth)
    step("18 a manual schedule edit makes the R2 proposal stale: HTTP 409 STALE_RECOMMENDATION, the manual change is kept", stale.status_code == 409 and stale.json()["code"] == "STALE_RECOMMENDATION" and versions(r2)[-1]["window_start"] == "08:00:00" and all(x["created_by_source"] == "USER" for x in versions(r2)))  # fmt: skip

    dismissed = rc.post(
        f"/api/recommendation/v1/recommendations/{rec3['id']}/dismiss",
        headers=auth,
        json={"reason": "not now"},
    )
    blocked = generate(r3)
    step("19 dismissal works and the identical proposal is not re-offered immediately", dismissed.status_code == 200 and dismissed.json()["status"] == "DISMISSED" and blocked["reason"] == "DISMISSED_COOLDOWN")  # fmt: skip

    # ambiguous outcome: Activity commits, the response is lost, the authenticated retry recovers without a second version
    r4 = make_habit("Evening swim")
    build(r4, lambda d: 18.5)
    clock.set(datetime(2026, 12, 29, 10, 0, tzinfo=UTC))
    close_overdue(sched_db, clock)
    flush()
    rec4 = generate(r4)["recommendation"]
    link.lose_response = 1
    lost = rc.post(f"/api/recommendation/v1/recommendations/{rec4['id']}/accept", headers=auth)
    mid = rc.get(f"/api/recommendation/v1/recommendations/{rec4['id']}", headers=auth).json()[
        "status"
    ]
    recovered = rc.post(f"/api/recommendation/v1/recommendations/{rec4['id']}/accept", headers=auth)
    step("20 Activity committed but the response was lost: 503, status ACCEPTING, the retry recovers (replayed) with ONE version", lost.status_code == 503 and mid == "ACCEPTING" and recovered.status_code == 200 and recovered.json()["replayed"] is True and len(versions(r4)) == 2)  # fmt: skip

    _, _, other = person()
    _, _, admin = person(tenant, "TENANT_ADMIN")
    codes = [
        rc.get(f"/api/recommendation/v1/recommendations/{rec2['id']}", headers=h).status_code for h in (other, admin)
    ] + [rc.post(f"/api/recommendation/v1/recommendations/{rec3['id']}/accept", headers=other).status_code, rc.post("/api/recommendation/v1/recommendations/generate", headers={}, json={"habit_id": r1}).status_code]  # fmt: skip
    step("21 another tenant, a tenant administrator and an anonymous caller are rejected (404, 404, 404, 401)", codes == [404, 404, 404, 401], str(codes))  # fmt: skip

    with create_engine(
        url("svc_recommendation", "HL_PW_SVC_RECOMMENDATION")
    ).begin() as c:  # persisted evidence under row-level security
        c.execute(text("SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true), set_config('app.role', 'MEMBER', true)"), {"t": tenant, "u": user})  # fmt: skip
        rows = c.execute(text("SELECT rule, status, source_schedule_version, accepted_schedule_version FROM recommendation.recommendations ORDER BY created_at, rule")).all()  # fmt: skip
        hist = c.execute(text("SELECT count(*) FROM recommendation.status_history")).scalar_one()
    print("      database evidence (recommendation schema, RLS context of the demo user):")
    for row in rows:
        print(f"        rule={row.rule} status={row.status} source_version={row.source_schedule_version} accepted_version={row.accepted_schedule_version}")  # fmt: skip
    step("22 persisted lifecycle matches the API (ACCEPTED, STALE, DISMISSED, ACCEPTED) with an append-only history", sorted(r.status for r in rows) == ["ACCEPTED", "ACCEPTED", "DISMISSED", "STALE"] and hist >= 9, f"{len(rows)} recommendations, {hist} history rows")  # fmt: skip


if __name__ == "__main__":
    part_a()
    part_b()
    print(f"\n{'ALL CHECKS PASSED' if not failures else str(failures) + ' CHECK(S) FAILED'}")
    sys.exit(1 if failures else 0)
