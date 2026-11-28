"""The committed Analytics API contract, and the consumer's view of the 14 upstream event contracts."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from hl_activity.events import EVENT_TYPES as ACTIVITY_EVENTS
from hl_analytics.contracts import IGNORED_TYPES, MODELS, SUPPORTED
from hl_challenge.events import EVENT_TYPES as CHALLENGE_EVENTS

REPO = Path(__file__).resolve().parents[1]
SPEC_FILE = REPO / "docs" / "openapi" / "analytics-service.json"
EVENTS = REPO / "contracts" / "events"
P = "/api/analytics/v1"
EXPECTED = {
    f"{P}/dashboard", f"{P}/habits/{{habit_id}}/summary", f"{P}/habits/{{habit_id}}/timing-profile",
    f"{P}/habits/{{habit_id}}/recommendation-input", f"{P}/cohort", f"{P}/challenges/{{challenge_id}}/progress",
    "/api/analytics/health/live", "/api/analytics/health/ready",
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
    assert _spec() == json.loads(module.generate_analytics()), (
        "run scripts/dev/export_openapi.py and commit the result"
    )


def test_the_surface_is_read_only_and_has_no_ingestion_or_operator_path() -> None:
    spec = _spec()
    assert set(spec["paths"]) == EXPECTED
    for path, ops in spec["paths"].items():
        assert set(ops) == {"get"}, path
        assert not any(w in path for w in ("event", "rebuild", "refresh", "admin")), path
    assert "HTTPBearer" in json.dumps(spec["components"]["securitySchemes"])


def test_no_response_model_carries_identity_or_contact_fields() -> None:
    forbidden = {
        "tenant_id",
        "user_id",
        "owner_tenant_id",
        "email",
        "alias",
        "display_name",
        "token",
    }
    for name, schema in _spec()["components"]["schemas"].items():
        assert not forbidden & set(schema.get("properties", {})), name


def test_rate_conventions_are_documented_in_the_contract() -> None:
    schemas = _spec()["components"]["schemas"]
    assert (
        "fraction" in json.dumps(schemas["Totals"]).lower()
        and "percentage"
        in schemas["HabitSummary"]["properties"]["consistency_score"]["description"]
    )
    assert "Eight ISO weeks" in schemas["HabitSummary"]["properties"]["trend"]["description"]


def test_every_upstream_event_type_is_either_consumed_or_explicitly_ignored() -> None:
    upstream = set(ACTIVITY_EVENTS) | set(CHALLENGE_EVENTS)
    assert (
        len(upstream) == 14 and upstream == SUPPORTED | IGNORED_TYPES
    )  # nothing was forgotten when reviewing the 7 + 7 contracts


@pytest.mark.parametrize("event_type", sorted(MODELS))
def test_every_field_the_consumer_reads_exists_in_the_committed_producer_schema(
    event_type: str,
) -> None:
    schema = json.loads((EVENTS / f"{event_type}.v1.schema.json").read_text(encoding="utf-8"))
    producer_fields = set(schema["properties"]["data"]["properties"])
    needed = set(MODELS[event_type].model_fields)
    assert needed <= producer_fields, (event_type, needed - producer_fields)
    assert (
        schema["properties"]["version"] == {"const": 1} and "correlation_id" in schema["properties"]
    )  # versioned, correlated envelope


def test_the_additive_extensions_are_in_the_committed_contracts_and_optional() -> None:
    for t in (
        "activity.occurrence.completed",
        "activity.occurrence.missed",
        "activity.occurrence.corrected",
    ):
        data = json.loads((EVENTS / f"{t}.v1.schema.json").read_text(encoding="utf-8"))[
            "properties"
        ]["data"]
        assert {"schedule_version_id", "timezone"} <= set(data["properties"]) and not {
            "schedule_version_id",
            "timezone",
        } & set(data.get("required", []))
    version = json.loads(
        (EVENTS / "activity.schedule.version_created.v1.schema.json").read_text(encoding="utf-8")
    )["properties"]["data"]
    assert "user_id" in version["properties"] and "user_id" not in version.get("required", [])
