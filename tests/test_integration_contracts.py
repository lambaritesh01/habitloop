"""Committed Integration API and the Challenge/Integration event contracts must match the code and expose no internals."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from hl_challenge.events import EVENT_TYPES as CHALLENGE_EVENTS
from hl_challenge.events import json_schemas as challenge_schemas
from hl_integration.events import EVENT_TYPES as INTEGRATION_EVENTS
from hl_integration.events import json_schemas as integration_schemas

REPO = Path(__file__).resolve().parents[1]
SPEC_FILE = REPO / "docs" / "openapi" / "integration-service.json"
EVENTS_DIR = REPO / "contracts" / "events"
P = "/api/integration/v1"
EXPECTED = {
    f"{P}/partners", f"{P}/connections", f"{P}/connections/{{connection_id}}", f"{P}/connections/{{connection_id}}/habit",
    f"{P}/connections/{{connection_id}}/disconnect", f"{P}/events", f"{P}/events/{{event_id}}",
    f"{P}/partners/habitloop-connect/events", "/api/integration/health/live", "/api/integration/health/ready",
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
    assert _spec() == json.loads(module.generate_integration()), (
        "run scripts/dev/export_openapi.py and commit the result"
    )


def test_the_surface_is_exactly_the_documented_one_and_has_no_internal_operations() -> None:
    spec = _spec()
    assert set(spec["paths"]) == EXPECTED
    for path in spec["paths"]:
        assert not any(
            word in path for word in ("replay", "activity-log", "normalis", "worker", "outbox")
        ), path
    assert set(spec["paths"][f"{P}/events"]) == {"get"} and set(
        spec["paths"][f"{P}/events/{{event_id}}"]
    ) == {"get"}
    assert "HTTPBearer" in json.dumps(spec["components"]["securitySchemes"])


def test_the_partner_endpoint_documents_the_signature_headers_and_is_not_bearer_protected() -> None:
    op = _spec()["paths"][f"{P}/partners/habitloop-connect/events"]["post"]
    assert {"X-HL-Key-Id", "X-HL-Timestamp", "X-HL-Signature"} <= {
        p["name"] for p in op["parameters"]
    }
    assert not op.get("security")  # authenticated by HMAC, not by a user JWT
    assert {"200", "202", "400", "401", "403", "409", "413", "422"} <= set(op["responses"])
    assert not [
        p for p in op["parameters"] if p["name"].lower() in ("tenant_id", "user_id", "x-tenant-id")
    ]


def test_requests_reject_unknown_fields_and_never_accept_identity() -> None:
    schemas = _spec()["components"]["schemas"]
    for name in ("ConnectionCreate", "HabitMap"):
        assert schemas[name]["additionalProperties"] is False, name
        assert not {"tenant_id", "user_id"} & set(schemas[name]["properties"]), name
    assert "signing_secret" in schemas["ConnectionCreated"]["properties"]
    for name in ("ConnectionOut", "EventOut"):  # secrets and raw payloads are never part of reads
        assert not {"signing_secret", "payload", "tenant_id", "user_id"} & set(
            schemas[name]["properties"]
        ), name


def test_committed_event_schemas_match_the_code() -> None:
    expected = {**challenge_schemas(), **integration_schemas()}
    for name, schema in expected.items():
        committed = json.loads((EVENTS_DIR / f"{name}.v1.schema.json").read_text(encoding="utf-8"))
        assert committed == json.loads(json.dumps(schema, sort_keys=True)), (
            f"{name}: run scripts/dev/export_event_contracts.py"
        )
    assert {p.name for p in EVENTS_DIR.glob("*.schema.json")} == {
        f"{n}.v1.schema.json" for n in [*expected, *_activity()]
    }


def _activity() -> list[str]:
    from hl_activity.events import EVENT_TYPES

    return list(EVENT_TYPES)


@pytest.mark.parametrize("name", sorted([*CHALLENGE_EVENTS, *INTEGRATION_EVENTS]))
def test_new_event_contracts_are_strict_and_free_of_personal_data_and_secrets(name: str) -> None:
    text = (EVENTS_DIR / f"{name}.v1.schema.json").read_text(encoding="utf-8").lower()
    for forbidden in (
        "email",
        "token",
        "jwt",
        "password",
        "authorization",
        "alias",
        "display_name",
        "secret",
        "signature",
        "payload",
    ):
        assert forbidden not in text, (name, forbidden)
    assert (
        '"additionalproperties": false' in text
        and '"version"' in text
        and '"correlation_id"' in text
    )
