"""Committed Activity API and event contracts must match the code and stay free of secrets."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from hl_activity.events import EVENT_TYPES, json_schemas

REPO = Path(__file__).resolve().parents[1]
SPEC_FILE = REPO / "docs" / "openapi" / "activity-service.json"
EVENTS_DIR = REPO / "contracts" / "events"
EXPECTED_PATHS = {
    "/api/activity/v1/habits",
    "/api/activity/v1/habits/{habit_id}",
    "/api/activity/v1/habits/{habit_id}/archive",
    "/api/activity/v1/habits/{habit_id}/schedule",
    "/api/activity/v1/habits/{habit_id}/schedule-versions",
    "/api/activity/v1/habits/{habit_id}/occurrences",
    "/api/activity/v1/habits/{habit_id}/logs",
    "/api/activity/v1/occurrences/today",
    "/api/activity/v1/occurrences/{occurrence_id}",
    "/api/activity/v1/occurrences/{occurrence_id}/missed",
    "/api/activity/health/live",
    "/api/activity/health/ready",
}


def _spec() -> dict[str, Any]:
    spec: dict[str, Any] = json.loads(SPEC_FILE.read_text(encoding="utf-8"))
    return spec


def test_committed_openapi_documents_the_expected_surface() -> None:
    spec = _spec()
    assert set(spec["paths"]) == EXPECTED_PATHS
    assert "HTTPBearer" in json.dumps(spec["components"]["securitySchemes"])
    log = spec["paths"]["/api/activity/v1/habits/{habit_id}/logs"]["post"]
    assert {"200", "201", "400", "401", "404", "409", "422"} <= set(log["responses"])
    params = {p["name"] for p in log["parameters"]}
    assert "Idempotency-Key" in params


def test_requests_reject_unknown_fields_and_never_accept_identity() -> None:
    schemas = _spec()["components"]["schemas"]
    for name in ("HabitCreate", "HabitPatch", "LogCreate", "ScheduleIn"):
        assert schemas[name]["additionalProperties"] is False, name
        assert not {"tenant_id", "user_id"} & set(schemas[name]["properties"]), name


def test_committed_openapi_matches_the_generated_document() -> None:
    spec = importlib.util.spec_from_file_location(
        "export_openapi", REPO / "scripts" / "dev" / "export_openapi.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["export_openapi"] = module
    spec.loader.exec_module(module)
    generated = json.loads(module.generate_activity())
    assert _spec() == generated, "run scripts/dev/export_openapi.py and commit the result"


def test_committed_event_schemas_match_the_code() -> None:
    expected = json_schemas()
    files = {p.name for p in EVENTS_DIR.glob("activity.*.schema.json")}
    assert files == {f"{name}.v1.schema.json" for name in EVENT_TYPES}, (
        "run scripts/dev/export_event_contracts.py"
    )
    for name, schema in expected.items():
        committed = json.loads((EVENTS_DIR / f"{name}.v1.schema.json").read_text(encoding="utf-8"))
        assert committed == json.loads(json.dumps(schema, sort_keys=True)), name


@pytest.mark.parametrize("name", sorted(EVENT_TYPES))
def test_event_schemas_exclude_personal_data_and_secrets(name: str) -> None:
    text = (EVENTS_DIR / f"{name}.v1.schema.json").read_text(encoding="utf-8").lower()
    if (
        name == "activity.habit.updated"
    ):  # carries only the NAMES of changed fields, never their values
        text = text.replace('"description"', "")
    for forbidden in (
        "email",
        "token",
        "jwt",
        "password",
        "authorization",
        "habit_name",
        "description",
        "note",
    ):
        assert forbidden not in text, (name, forbidden)
    assert '"additionalproperties": false' in text
