"""Walk the registration -> login -> tenant-authorization flow against the RUNNING User Service.

Uses the seeded demo accounts (see seed_demo.py) plus one fresh invitation-based registration per run.
Prints status codes and outcomes only: no passwords, tokens or invitation secrets.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

import httpx

BASE = os.environ.get("HL_DEMO_BASE_URL", "http://127.0.0.1:8001") + "/api/user/v1"
SECRETS = Path(os.environ["LOCALAPPDATA"]) / "NAGP-AWS" / "habitloop" / "secrets"
passwords = json.loads((SECRETS / "demo-users.json").read_text(encoding="utf-8"))
client = httpx.Client(timeout=15)
failures = 0


def step(label: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += 0 if ok else 1
    print(f"{'PASS' if ok else 'FAIL'}  {label}{(' - ' + detail) if detail else ''}")


def login(email: str) -> dict[str, str]:
    r = client.post(f"{BASE}/auth/login", json={"email": email, "password": passwords[email]})
    assert r.status_code == 200, f"login failed for {email}: {r.status_code}"
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


alice, bob, gina = (
    login(e) for e in ("alice@example.test", "bob@example.test", "gina@example.test")
)
step("login as admin, member and second-tenant admin issues tokens", True)

a_me = client.get(f"{BASE}/users/me", headers=alice).json()
b_me = client.get(f"{BASE}/users/me", headers=bob).json()
g_me = client.get(f"{BASE}/users/me", headers=gina).json()
step(
    "alice (admin) and bob (member) share a tenant",
    a_me["tenant_id"] == b_me["tenant_id"],
    f"roles {a_me['role']}/{b_me['role']}",
)
step("gina is in a different tenant", g_me["tenant_id"] != a_me["tenant_id"])

t = client.get(f"{BASE}/tenants/me", headers=bob).json()
step("member reads own tenant info", t["name"] == "Acme Wellness", f"{t['member_count']} members")

step(
    "admin lists members", len(client.get(f"{BASE}/tenants/me/members", headers=alice).json()) >= 2
)
r = client.get(f"{BASE}/tenants/me/members", headers=bob)
step("member is forbidden from listing members", r.status_code == 403, r.json()["code"])
r = client.post(f"{BASE}/tenants/me/invites", headers=bob)
step("member is forbidden from creating invitations", r.status_code == 403, r.json()["code"])

r = client.get(f"{BASE}/tenants/me", headers={**gina, "X-Tenant-ID": a_me["tenant_id"]})
step("tenant header override rejected", r.status_code == 403, r.json()["code"])
r = client.get(f"{BASE}/tenants/me?tenant_id={a_me['tenant_id']}", headers=gina)
step("tenant query override rejected", r.status_code == 403)
g_members = client.get(f"{BASE}/tenants/me/members", headers=gina).json()
step(
    "gina's member list contains no Acme users",
    all(
        "acme" not in m["display_name"].lower() and m["email"] == "gina@example.test"
        for m in g_members
    ),
)

inv = client.post(f"{BASE}/tenants/me/invites", headers=alice)
step(
    "admin creates a 7-day single-use invitation",
    inv.status_code == 201,
    inv.json()["expires_at"][:10],
)
token = inv.json()["token"]
new_email = f"demo-{secrets.token_hex(4)}@example.test"
body = {
    "email": new_email,
    "password": "Demo-" + secrets.token_urlsafe(18),
    "display_name": "Demo Joiner",
    "timezone": "UTC",
    "tenant": {"mode": "join", "invite_token": token},
}
r = client.post(f"{BASE}/auth/register", json=body)
step(
    "registration through the invitation succeeds",
    r.status_code == 201,
    r.json().get("user", {}).get("role", ""),
)
r = client.post(
    f"{BASE}/auth/register", json={**body, "email": f"demo-{secrets.token_hex(4)}@example.test"}
)
step("the same invitation cannot be reused", r.status_code == 409, r.json()["code"])
r = client.post(
    f"{BASE}/auth/login", json={"email": "alice@example.test", "password": "wrong-password-1"}
)
step("wrong password is a generic 401", r.status_code == 401, r.json()["code"])
step("no credentials -> 401", client.get(f"{BASE}/users/me").status_code == 401)

print("\nALL STEPS PASSED" if failures == 0 else f"\n{failures} STEP(S) FAILED")
sys.exit(1 if failures else 0)
