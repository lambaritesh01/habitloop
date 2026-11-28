"""Shared builder for the event JSON Schemas published under ``contracts/events/``."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


def build_json_schemas(
    event_types: dict[str, type[BaseModel]], schema_version: int
) -> dict[str, dict[str, Any]]:
    """Envelope schema per event type whose ``data`` is the type's pydantic model schema."""
    out: dict[str, dict[str, Any]] = {}
    for type_name, model in event_types.items():
        schema = model.model_json_schema()
        schema["title"] = type_name
        out[type_name] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": f"habitloop/events/{type_name}/v{schema_version}",
            "type": "object",
            "title": type_name,
            "properties": {
                "event_id": {"type": "string", "format": "uuid"},
                "type": {"const": type_name},
                "version": {"const": schema_version},
                "tenant_id": {"type": "string", "format": "uuid"},
                "correlation_id": {"type": ["string", "null"]},
                "occurred_at": {"type": "string", "format": "date-time"},
                "data": schema,
            },
            "required": ["event_id", "type", "version", "tenant_id", "occurred_at", "data"],
            "additionalProperties": False,
        }
    return out
