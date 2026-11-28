"""The committed Recommendation API contract and the two contract extensions it relies on (Activity, Analytics)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
OPENAPI = REPO / "docs" / "openapi"
P = "/api/recommendation/v1"
EXPECTED = {
    f"{P}/recommendations/generate": {"post"},
    f"{P}/recommendations": {"get"},
    f"{P}/recommendations/{{recommendation_id}}": {"get"},
    f"{P}/recommendations/{{recommendation_id}}/accept": {"post"},
    f"{P}/recommendations/{{recommendation_id}}/dismiss": {"post"},
    "/api/recommendation/health/live": {"get"},
    "/api/recommendation/health/ready": {"get"},
}


def _load(name: str) -> dict[str, Any]:
    spec: dict[str, Any] = json.loads((OPENAPI / name).read_text(encoding="utf-8"))
    return spec


def test_committed_openapi_matches_the_generated_documents() -> None:
    loaded = importlib.util.spec_from_file_location(
        "export_openapi", REPO / "scripts" / "dev" / "export_openapi.py"
    )
    assert loaded and loaded.loader
    module = importlib.util.module_from_spec(loaded)
    sys.modules["export_openapi"] = module
    loaded.loader.exec_module(module)
    for filename, build in module.TARGETS.items():
        assert _load(filename) == json.loads(build()), (
            f"run scripts/dev/export_openapi.py ({filename})"
        )


def test_the_recommendation_surface_is_exactly_the_documented_one() -> None:
    spec = _load("recommendation-service.json")
    assert {path: set(ops) for path, ops in spec["paths"].items()} == EXPECTED
    assert "HTTPBearer" in json.dumps(spec["components"]["securitySchemes"])
    text = json.dumps(spec)
    assert "tenant_id" not in text and "user_id" not in text


def test_requests_accept_no_identity_and_responses_carry_none() -> None:
    schemas = _load("recommendation-service.json")["components"]["schemas"]
    for name in ("GenerateRequest", "DismissRequest"):
        assert schemas[name].get("additionalProperties") is False
        assert not {"tenant_id", "user_id"} & set(schemas[name]["properties"])
    for name, schema in schemas.items():
        assert not {"tenant_id", "user_id", "email", "alias"} & set(schema.get("properties", {})), (
            name
        )


def test_generate_documents_every_outcome_and_blocked_reason() -> None:
    schema = _load("recommendation-service.json")["components"]["schemas"]["GenerateResult"]
    assert set(schema["properties"]["outcome"]["enum"]) == {
        "RECOMMENDED",
        "EXISTING",
        "INSUFFICIENT_HISTORY",
        "NO_QUALIFYING_RECOMMENDATION",
        "BLOCKED",
    }
    assert "PENDING_SCHEDULE_CHANGE" in schema["properties"]["reason"]["description"]


def test_the_status_lifecycle_is_the_documented_one() -> None:
    schemas = _load("recommendation-service.json")["components"]["schemas"]
    assert set(schemas["RecommendationOut"]["properties"]["status"]["enum"]) == {
        "ACTIVE",
        "ACCEPTING",
        "ACCEPTED",
        "DISMISSED",
        "STALE",
        "EXPIRED",
    }


def test_activity_documents_the_conditional_and_idempotent_schedule_change() -> None:
    spec = _load("activity-service.json")
    op = spec["paths"]["/api/activity/v1/habits/{habit_id}/schedule"]["patch"]
    headers = {p["name"] for p in op["parameters"] if p["in"] == "header"}
    assert {"Expected-Schedule-Version", "Idempotency-Key", "X-Schedule-Source"} <= headers
    assert "SCHEDULE_VERSION_CONFLICT" in op["responses"]["409"]["description"]
    assert "created_by_source" in spec["components"]["schemas"]["ScheduleVersionOut"]["properties"]


def test_analytics_exposes_the_version_scoped_block_additively() -> None:
    schemas = _load("analytics-service.json")["components"]["schemas"]
    props = schemas["RecommendationInput"]["properties"]
    assert {
        "observation_window",
        "last_21_days",
        "last_7_days",
        "timing",
        "data_gaps",
        "freshness",
        "version_scoped",
    } <= set(props)
    assert set(schemas["VersionScope"]["properties"]) >= {
        "schedule_version_id",
        "observation_window",
        "weekdays",
        "bucket_counts",
        "completions",
    }
