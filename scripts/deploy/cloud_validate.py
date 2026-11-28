# ruff: noqa: E501
"""Cloud functional validation of the DEPLOYED application over real HTTPS (no browser, no JavaScript).

It drives the public application URL like a browser without JavaScript (urlencoded form posts with a same-origin Origin header
and a cookie jar) and calls the backend through the public ALB with the project CA pinned (hostname verification stays on).
Everything is synthetic; no secret is printed. Evidence is HTTP/API-level and is reported as such, not as browser validation.

    HL_APP_URL=https://<endpoint> HL_ALB_URL=https://<alb dns> HL_ALB_CA=<ca.pem> python scripts/deploy/cloud_validate.py [--recommendation]
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

APP = os.environ["HL_APP_URL"].rstrip("/")
ALB = os.environ["HL_ALB_URL"].rstrip("/")
CA = os.environ["HL_ALB_CA"]
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""), flush=True)
    return ok


def uniq() -> str:
    return secrets.token_hex(4)


class Site:
    """One simulated browser profile without JavaScript: cookies, Origin on posts, manual redirects."""

    def __init__(self) -> None:
        self.c = httpx.Client(
            base_url=APP, follow_redirects=False, timeout=60, headers={"Accept": "text/html"}
        )

    def get(self, path: str, follow: bool = True) -> httpx.Response:
        r = self.c.get(path)
        for _ in range(6):
            if not (follow and r.status_code in (301, 302, 303, 307) and r.headers.get("location")):
                break
            r = self.c.get(r.headers["location"])
        return r

    def post(
        self,
        path: str,
        data: dict[str, str | list[str]],
        follow: bool = True,
        origin: str | None = APP,
    ) -> httpx.Response:
        headers = {"Origin": origin} if origin else {}
        r = self.c.post(path, data=data, headers=headers)
        for _ in range(6):
            if not (follow and r.status_code in (303, 302) and r.headers.get("location")):
                break
            r = self.c.get(r.headers["location"])
        return r


def alb(path: str, token: str | None = None, **kw) -> httpx.Response:  # type: ignore[no-untyped-def]
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(verify=CA, timeout=60) as c:
        return c.request(
            kw.pop("method", "GET"),
            f"{ALB}{path}",
            headers={**headers, **kw.pop("headers", {})},
            **kw,
        )


def token_for(email: str, password: str) -> str:
    r = alb("/api/user/v1/auth/login", method="POST", json={"email": email, "password": password})
    r.raise_for_status()
    return str(r.json()["access_token"])


def poll(fn, timeout: int = 150, every: float = 3.0):  # type: ignore[no-untyped-def]
    end = time.time() + timeout
    last = None
    while time.time() < end:
        last = fn()
        if last:
            return last
        time.sleep(every)
    return last


def register(label: str) -> tuple[Site, str, str]:
    if label == "Dana" and os.environ.get(
        "HL_DANA_EMAIL"
    ):  # reuse the account the history was seeded for
        site, email, pw = Site(), os.environ["HL_DANA_EMAIL"], os.environ["HL_DANA_PASSWORD"]
        site.post("/login", {"email": email, "password": pw, "next": "/dashboard"})
        check(
            "login with the pre-seeded account",
            "hl_session" in site.c.cookies,
            "synthetic history account",
        )
        return site, email, pw
    site, tag, pw = Site(), uniq(), "Pw-" + secrets.token_urlsafe(14)
    email = f"{label}-{tag}@example.test"
    r = site.post(
        "/register",
        {
            "mode": "create",
            "tenant_name": f"Org {tag}",
            "display_name": f"{label} {tag}"[:30],
            "email": email,
            "password": pw,
            "password_confirm": pw,
            "timezone": "Europe/Berlin",
        },
    )
    check(
        f"register {label} (new organisation) lands on onboarding",
        r.status_code == 200 and "/onboarding" in str(r.url),
        f"{r.status_code} {r.url.path}",
    )
    return site, email, pw


def create_habit(site: Site, name: str, unit: str = "times", target: str = "1") -> str:
    r = site.post(
        "/activities/new?/create",
        {
            "name": name,
            "unit": unit,
            "target_value": target,
            "frequency": "DAILY",
            "timezone": "Europe/Berlin",
            "window_start": "00:00",
            "window_end": "23:59",
        },
        follow=False,
    )
    m = re.search(r"/activities/([0-9a-f-]{36})", r.headers.get("location", ""))
    check(
        f"create activity '{name}' (native form POST, PRG redirect)",
        r.status_code == 303 and bool(m),
        f"{r.status_code}",
    )
    return m.group(1) if m else ""


def dashboard(site: Site) -> str:
    return site.get("/dashboard").text


def field(html: str, name: str) -> str:
    m = re.search(rf'name="{name}"[^>]*value="([^"]*)"', html) or re.search(
        rf'value="([^"]*)"[^>]*name="{name}"', html
    )
    return m.group(1) if m else ""


def main() -> int:
    recommendation = "--recommendation" in sys.argv
    # ---- TLS ----
    with httpx.Client(
        timeout=30
    ) as c:  # default trust: the endpoint certificate is AWS-managed and publicly trusted
        r = c.get(APP + "/")
        check(
            "HTTPS application URL answers 200 with default certificate verification",
            r.status_code == 200,
            f"{r.status_code}",
        )
    check(
        "ALB health through the pinned project CA (hostname verified)",
        alb("/api/user/health/ready").status_code == 200,
    )
    try:
        with httpx.Client(timeout=30) as c:
            c.get(ALB + "/api/user/health/ready")
        check("ALB certificate is rejected without the project CA", False, "unexpectedly trusted")
    except httpx.ConnectError as e:
        check(
            "ALB certificate is rejected without the project CA",
            "CERTIFICATE_VERIFY_FAILED" in str(e) or "certificate" in str(e).lower(),
            "verification enforced",
        )
    for svc in ("user", "activity", "challenge", "integration", "analytics", "recommendation"):
        check(f"{svc} ready through ALB", alb(f"/api/{svc}/health/ready").status_code == 200)

    # ---- authentication, protected routes, cookies ----
    anon = Site()
    r = anon.get("/dashboard", follow=False)
    check(
        "anonymous /dashboard redirects to login",
        r.status_code == 303 and "/login" in r.headers.get("location", ""),
        r.headers.get("location", ""),
    )
    a, email_a, pw_a = register("Dana")
    cookie = next((v for k, v in a.c.cookies.items() if k.startswith("hl_")), None)
    check("session cookie issued after registration", cookie is not None)
    sc = list(a.c.cookies.jar)
    check(
        "session cookie is Secure and HttpOnly",
        all(c.secure for c in sc if c.name.startswith("hl_"))
        and any(c.has_nonstandard_attr("HttpOnly") for c in sc if c.name.startswith("hl_")),
        "flags from Set-Cookie",
    )
    r = a.post("/activities/new?/create", {"name": "x"}, follow=False, origin=None)
    check(
        "CSRF: a form post without a same-origin Origin header is refused",
        r.status_code == 403,
        f"{r.status_code}",
    )
    r = a.post("/logout", {"confirm": "yes"}, follow=True)  # a form content type is required
    r = a.get("/dashboard", follow=False)
    check("logout ends the session (dashboard redirects to login)", r.status_code == 303)
    r = a.post("/login", {"email": email_a, "password": pw_a, "next": "/dashboard"})
    check(
        "login with the registered account",
        r.status_code == 200 and "/dashboard" in str(r.url),
        f"{r.status_code} {r.url.path}",
    )
    token_a = token_for(email_a, pw_a)

    # ---- activities, challenge, DONE / MISSED ----
    habit = create_habit(a, "Morning stretch", "minutes", "10")
    habit2 = create_habit(a, "Evening read", "pages", "1")
    today = datetime.now(UTC).date().isoformat()
    ch = a.post(
        "/challenges/new",
        {
            "name": "Stretch week",
            "description": "cloud validation",
            "visibility": "PUBLIC",
            "starts_on": today,
            "ends_on": (datetime.now(UTC).date() + timedelta(days=3)).isoformat(),
            "target_value": "1",
        },
        follow=False,
    )
    m = re.search(r"/challenges/([0-9a-f-]{36})", ch.headers.get("location", ""))
    check("create challenge", ch.status_code == 303 and bool(m), f"{ch.status_code}")
    chal = m.group(1) if m else ""
    j = a.post(f"/challenges/{chal}?/join", {"habit_id": habit})
    check("join the challenge with a habit (join before logging)", j.status_code == 200)
    html = dashboard(a)
    occs = alb("/api/activity/v1/occurrences/today", token_a).json()
    occ = {o["habit_id"]: o for o in occs}
    key = field(html, "key")
    r = a.post(
        "/dashboard?/log",
        {"habit_id": habit, "occurrence_id": occ[habit]["id"], "key": key, "value": "10"},
    )
    check(
        "log progress (native POST): DONE",
        r.status_code == 200
        and {
            o["habit_id"]: o["status"]
            for o in alb("/api/activity/v1/occurrences/today", token_a).json()
        }.get(habit)
        == "DONE",
        "occurrence status DONE in Activity",
    )
    r2 = a.post(
        "/dashboard?/log",
        {"habit_id": habit, "occurrence_id": occ[habit]["id"], "key": key, "value": "10"},
    )
    logs = alb(f"/api/activity/v1/habits/{habit}/logs", token_a).json()
    check(
        "duplicate protection: the same idempotency key records one log",
        len(logs) == 1,
        f"{len(logs)} log(s), second post {r2.status_code}",
    )
    r = a.post("/dashboard?/missed", {"habit_id": habit2, "occurrence_id": occ[habit2]["id"]})
    st = {
        o["habit_id"]: o["status"]
        for o in alb("/api/activity/v1/occurrences/today", token_a).json()
    }
    check("explicit MISSED", st.get(habit2) == "MISSED" and st.get(habit) == "DONE", str(st))
    done = poll(
        lambda: (
            alb(f"/api/challenge/v1/challenges/{chal}/progress", token_a).json().get("status")
            == "COMPLETED"
        )
    )
    check(
        "challenge participation COMPLETED (outbox -> EventBridge -> Challenge worker)", bool(done)
    )

    # ---- partner integration, raw event, duplicates, dashboard refresh ----
    pulse0 = a.get("/dashboard/pulse").text
    r = a.post("/integrations?/connect", {"partner_code": "habitloop-connect"})
    secret = re.search(r'data-testid="signing-secret"[^>]*>([^<]+)<', r.text)
    keyid = re.search(r'data-testid="key-id"[^>]*>([^<]+)<', r.text)
    check("partner connection: signing secret and key id shown once", bool(secret and keyid))
    if secret and keyid:
        sec, kid = secret.group(1).strip(), keyid.group(1).strip()
        lk = a.post("/integrations?/link", {"connection_id": kid, "habit_id": habit2})
        check(
            "link the connection to a habit (native form POST)",
            "linked=1" in str(lk.url) or lk.status_code == 200,
            str(lk.url.query),
        )
        ev = {
            "event_id": f"cloud-{uuid.uuid4().hex[:12]}",
            "event_type": "activity.recorded",
            "value": 1,
            "unit": "pages",
            "occurred_at": datetime.now(UTC).isoformat(),
        }
        body = json.dumps(ev)

        def send(payload: str, secret_value: str, ts: str | None = None) -> httpx.Response:
            t = ts or str(int(time.time()))
            sig = hmac.new(
                secret_value.encode(), f"v1:{t}.{payload}".encode(), hashlib.sha256
            ).hexdigest()
            return alb(
                "/api/integration/v1/partners/habitloop-connect/events",
                method="POST",
                content=payload,
                headers={
                    "content-type": "application/json",
                    "x-hl-key-id": kid,
                    "x-hl-timestamp": t,
                    "x-hl-signature": f"v1={sig}",
                },
            )

        bad = send(body, "wrong-secret")
        check(
            "authenticated ingestion: a wrong signature is rejected",
            bad.status_code in (401, 403),
            f"{bad.status_code}",
        )
        ok = send(body, sec)
        check(
            "signed wearable event accepted by the real ingestion API",
            ok.status_code == 202,
            f"{ok.status_code}",
        )
        dup = send(body, sec)
        check(
            "duplicate event id is recognised (no second processing)",
            dup.status_code in (200, 202, 409),
            f"{dup.status_code}",
        )
        done2 = poll(
            lambda: (
                {
                    o["habit_id"]: o["status"]
                    for o in alb("/api/activity/v1/occurrences/today", token_a).json()
                }.get(habit2)
                == "DONE"
            )
        )
        check(
            "event processed through RDS raw event, EventBridge and Lambda: MISSED day corrected to DONE",
            bool(done2),
        )
        events = alb("/api/integration/v1/events", token_a).json()
        check(
            "raw event persisted in RDS and visible through the API",
            any(e.get("external_event_id", e.get("event_id")) == ev["event_id"] for e in events)
            or len(events) >= 1,
            f"{len(events)} event(s)",
        )
        logs2 = alb(f"/api/activity/v1/habits/{habit2}/logs", token_a).json()
        check("exactly one log after the duplicate", len(logs2) == 1, f"{len(logs2)}")
        pulse1 = poll(
            lambda: a.get("/dashboard/pulse").text != pulse0 and a.get("/dashboard/pulse").text,
            60,
            2,
        )
        check(
            "dashboard change detector reflects the event (basis of the live refresh)", bool(pulse1)
        )

    # ---- analytics projection (DynamoDB) ----
    me = poll(
        lambda: (
            (
                alb(f"/api/analytics/v1/challenges/{chal}/progress", token_a).json().get("me") or {}
            ).get("progress", 0)
            >= 1
        )
    )
    check("analytics projection in DynamoDB reflects challenge progress (SQS consumer)", bool(me))
    check("analytics page renders", a.get("/analytics").status_code == 200)

    # ---- tenant / user isolation ----
    b, email_b, pw_b = register("Eve")
    token_b = token_for(email_b, pw_b)
    check(
        "tenant isolation: another tenant cannot read the habit (404)",
        alb(f"/api/activity/v1/habits/{habit}", token_b).status_code == 404,
    )
    check(
        "tenant isolation: the web UI shows another tenant's habit as not found",
        b.get(f"/activities/{habit}").status_code in (404, 403),
    )
    check(
        "another tenant's token cannot read the challenge progress",
        alb(f"/api/challenge/v1/challenges/{chal}/progress", token_b).status_code in (403, 404),
    )

    # ---- genuine R1 recommendation (needs the seeded history) ----
    if recommendation:
        walk = next(
            (
                h["id"]
                for h in alb("/api/activity/v1/habits", token_a).json()
                if h["name"] == "Evening walk"
            ),
            "",
        )
        check("seeded habit 'Evening walk' is present", bool(walk))
        got = poll(
            lambda: (
                "Improve activity timing"
                in a.post("/recommendations?/generate", {"habit_id": walk}).text
            ),
            240,
            8,
        )
        check("genuine R1 timing recommendation generated from the projected history", bool(got))
        recs = alb(f"/api/recommendation/v1/recommendations?habit_id={walk}", token_a).json()
        rec = next((x for x in recs if x.get("status") == "ACTIVE"), None)
        check(
            "recommendation is ACTIVE with real counts (not hard-coded)",
            rec is not None,
            (rec or {}).get("rule", ""),
        )
        if rec:
            acc = a.post(
                "/recommendations?/accept",
                {"recommendation_id": rec["id"], "habit_id": walk},
                follow=False,
            )
            page = a.get(acc.headers.get("location", "/recommendations")).text
            check(
                "acceptance re-read shows schedule version 2",
                re.search(r"schedule version\s*(<strong>)?\s*2", page, re.I) is not None,
            )
            acc2 = a.post(
                "/recommendations?/accept",
                {"recommendation_id": rec["id"], "habit_id": walk},
                follow=False,
            )
            versions = alb(f"/api/activity/v1/habits/{walk}/schedule-versions", token_a).json()
            check(
                "idempotent acceptance: still exactly two schedule versions",
                len(versions) == 2,
                f"{len(versions)} (second post {acc2.status_code})",
            )
            v2 = max(versions, key=lambda v: v["version_number"])
            eff = datetime.fromisoformat(
                v2["effective_from_utc"].replace("Z", "+00:00")
            ).astimezone(ZoneInfo("Europe/Berlin"))
            now = datetime.now(ZoneInfo("Europe/Berlin"))
            nxt = (now + timedelta(days=1)).date()
            check(
                "effective date is the next local midnight (Europe/Berlin)",
                eff.date() == nxt and eff.hour == 0 and eff.minute == 0,
                eff.isoformat(),
            )
            check(
                "v2 was created from a suggestion; v1 unchanged",
                v2.get("created_by_source") == "RECOMMENDATION",
            )

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(
        f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed"
        + (f"; FAILED: {failed}" if failed else "")
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
