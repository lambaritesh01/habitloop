"""Seed SYNTHETIC demo data through the running User Service (default http://127.0.0.1:8001).

Creates two independent tenants: "Acme Wellness" (administrator + invited member) and "Globex
Fitness" (administrator), plus one pending invitation. Only ``@example.test`` addresses are used.
Generated passwords and the invitation token are written to files OUTSIDE the repository
(``%LOCALAPPDATA%/NAGP-AWS/habitloop/secrets``) and are never printed. Idempotent: re-running skips
accounts that already exist.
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
USERS_FILE, INVITES_FILE = SECRETS / "demo-users.json", SECRETS / "demo-invitations.json"

ACCOUNTS = [
    (
        "alice@example.test",
        "Alice Admin",
        "Europe/Berlin",
        {"mode": "create", "name": "Acme Wellness"},
    ),
    ("bob@example.test", "Bob Member", "America/New_York", "ACME"),
    (
        "gina@example.test",
        "Gina Globex",
        "Asia/Tokyo",
        {"mode": "create", "name": "Globex Fitness"},
    ),
]


def load(path: Path) -> dict[str, str]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def main() -> int:
    SECRETS.mkdir(parents=True, exist_ok=True)
    passwords = load(USERS_FILE)
    client = httpx.Client(timeout=15)
    tokens: dict[str, str] = {}

    def login(email: str) -> str | None:
        if email not in passwords:
            return None
        r = client.post(f"{BASE}/auth/login", json={"email": email, "password": passwords[email]})
        return r.json()["access_token"] if r.status_code == 200 else None

    for email, name, tz, tenant in ACCOUNTS:
        password = passwords.get(email) or "Demo-" + secrets.token_urlsafe(18)
        if tenant == "ACME":
            admin_token = tokens.get("alice@example.test") or login("alice@example.test")
            if admin_token is None:
                print(
                    "skip "
                    f"{email}: cannot log in as alice (existing demo data without saved passwords)"
                )
                continue
            invite = client.post(
                f"{BASE}/tenants/me/invites", headers={"Authorization": f"Bearer {admin_token}"}
            ).json()["token"]
            tenant = {"mode": "join", "invite_token": invite}
        body = {
            "email": email,
            "password": password,
            "display_name": name,
            "timezone": tz,
            "tenant": tenant,
        }
        r = client.post(f"{BASE}/auth/register", json=body)
        if r.status_code == 201:
            passwords[email] = password
            USERS_FILE.write_text(json.dumps(passwords, indent=2), encoding="utf-8")
            print(
                f"created {email} ({r.json()['user']['role']}) "
                f"in tenant {r.json()['tenant']['name']}"
            )
        elif r.status_code == 409 and r.json().get("code") == "EMAIL_ALREADY_REGISTERED":
            print(f"exists  {email}")
        else:
            print(f"FAILED  {email}: {r.status_code} {r.json().get('code')}")
            return 1
        tokens[email] = login(email) or ""

    alice = tokens.get("alice@example.test") or login("alice@example.test")
    if alice:
        pending = client.post(
            f"{BASE}/tenants/me/invites", headers={"Authorization": f"Bearer {alice}"}
        ).json()
        INVITES_FILE.write_text(
            json.dumps(
                {"acme_pending_invitation": pending["token"], "expires_at": pending["expires_at"]},
                indent=2,
            ),
            encoding="utf-8",
        )
        print("pending Acme invitation saved to the local secrets directory (token not printed)")
    print(f"credentials: {USERS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
