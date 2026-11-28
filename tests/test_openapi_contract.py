"""The committed User Service OpenAPI document must match what the code generates."""

from __future__ import annotations

import json
import re
from pathlib import Path

from hl_user.main import create_app

SPEC_FILE = Path(__file__).resolve().parents[1] / "docs" / "openapi" / "user-service.json"
EXPECTED_PATHS = {
    "/api/user/v1/auth/register",
    "/api/user/v1/auth/login",
    "/api/user/v1/users/me",
    "/api/user/v1/tenants/me",
    "/api/user/v1/tenants/me/members",
    "/api/user/v1/tenants/me/invites",
    "/api/user/health/live",
    "/api/user/health/ready",
}


def test_committed_openapi_matches_the_generated_document() -> None:
    generated = json.loads(json.dumps(create_app().openapi(), sort_keys=True))
    committed = json.loads(SPEC_FILE.read_text(encoding="utf-8"))
    assert committed == generated, "run scripts/dev/export_openapi.py and commit the result"


def test_openapi_documents_the_expected_surface_and_hides_secrets() -> None:
    spec = json.loads(SPEC_FILE.read_text(encoding="utf-8"))
    assert set(spec["paths"]) == EXPECTED_PATHS
    text = SPEC_FILE.read_text(encoding="utf-8").lower()
    for forbidden in ("password_hash", "token_hash", "failed_login", "locked_until"):
        assert forbidden not in text
    register = spec["paths"]["/api/user/v1/auth/register"]["post"]
    assert {"201", "400", "409", "410", "422"} <= set(register["responses"])
    schemas = spec["components"]["schemas"]
    for name in ("RegisterRequest", "LoginRequest", "NewTenant", "JoinTenant"):
        assert (
            schemas[name]["additionalProperties"] is False
        )  # unknown fields (e.g. tenant_id) rejected
    assert re.search(r"HTTPBearer", json.dumps(spec["components"]["securitySchemes"]))
