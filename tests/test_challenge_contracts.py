"""The committed Challenge API contract must match the code, expose the intended surface and hide internals."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
SPEC_FILE = REPO / "docs" / "openapi" / "challenge-service.json"
P = "/api/challenge/v1"
EXPECTED = {
    f"{P}/communities", f"{P}/communities/{{community_id}}", f"{P}/communities/{{community_id}}/members",
    f"{P}/communities/{{community_id}}/join", f"{P}/communities/{{community_id}}/leave",
    f"{P}/communities/{{community_id}}/members/{{user_id}}", f"{P}/challenges", f"{P}/challenges/{{challenge_id}}",
    f"{P}/challenges/{{challenge_id}}/cancel", f"{P}/challenges/{{challenge_id}}/join",
    f"{P}/challenges/{{challenge_id}}/leave", f"{P}/challenges/{{challenge_id}}/progress",
    f"{P}/challenges/{{challenge_id}}/leaderboard", f"{P}/challenges/{{challenge_id}}/invitations",
    f"{P}/invitations", f"{P}/invitations/{{invitation_id}}/accept", f"{P}/invitations/{{invitation_id}}/decline",
    "/api/challenge/health/live", "/api/challenge/health/ready",
}  # fmt: skip


def _spec() -> dict[str, Any]:
    spec: dict[str, Any] = json.loads(SPEC_FILE.read_text(encoding="utf-8"))
    return spec


def test_committed_openapi_matches_the_generated_document() -> None:
    loaded = importlib.util.spec_from_file_location(
        "export_openapi", REPO / "scripts" / "dev" / "export_openapi.py"
    )
    assert loaded and loaded.loader
    module = importlib.util.module_from_spec(loaded)
    sys.modules["export_openapi"] = module
    loaded.loader.exec_module(module)
    assert _spec() == json.loads(module.generate_challenge()), (
        "run scripts/dev/export_openapi.py and commit the result"
    )


def test_the_surface_is_exactly_the_documented_one_and_progress_is_read_only() -> None:
    spec = _spec()
    assert set(spec["paths"]) == EXPECTED
    assert set(spec["paths"][f"{P}/challenges/{{challenge_id}}/progress"]) == {"get"}
    assert "HTTPBearer" in json.dumps(spec["components"]["securitySchemes"])
    assert not [p for p in spec["paths"] if "event" in p]  # no event ingestion over HTTP


def test_requests_reject_unknown_fields_and_never_accept_identity() -> None:
    schemas = _spec()["components"]["schemas"]
    for name in (
        "CommunityCreate",
        "ChallengeCreate",
        "ChallengePatch",
        "JoinRequest",
        "InvitationCreate",
    ):
        assert schemas[name]["additionalProperties"] is False, name
        assert not {"tenant_id", "user_id", "created_by"} & set(schemas[name]["properties"]), name


def test_public_responses_never_carry_internal_identifiers() -> None:
    schemas = _spec()["components"]["schemas"]
    assert not {"owner_tenant_id", "tenant_id", "created_by", "user_id"} & set(
        schemas["ChallengeOut"]["properties"]
    )
    assert set(schemas["LeaderboardEntry"]["properties"]) == {"rank", "alias", "progress", "is_me"}
    blob = SPEC_FILE.read_text(encoding="utf-8").lower()
    for forbidden in ("email", "password", "owner_tenant", "token_hash"):
        assert forbidden not in blob


def test_representative_examples_exist_for_requests_and_responses() -> None:
    schemas = _spec()["components"]["schemas"]
    for name in (
        "CommunityCreate",
        "ChallengeCreate",
        "JoinRequest",
        "ChallengeOut",
        "ProgressOut",
        "LeaderboardEntry",
    ):
        assert schemas[name].get("examples"), name
