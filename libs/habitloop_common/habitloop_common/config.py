"""Service registry and environment-driven settings (12-factor, HL_ prefix)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class ServiceSpec:
    slug: str
    title: str
    port: int
    schema: str | None  # PostgreSQL schema owned by the service (None = no relational store)
    description: str


SERVICES: dict[str, ServiceSpec] = {
    s.slug: s
    for s in (
        ServiceSpec(
            "user",
            "HabitLoop User Service",
            8001,
            "users",
            "Authentication and tenant-aware profile data.",
        ),
        ServiceSpec(
            "activity",
            "HabitLoop Activity Service",
            8002,
            "activity",
            "Habit setup and schedule rules.",
        ),
        ServiceSpec(
            "challenge",
            "HabitLoop Challenge Service",
            8003,
            "challenge",
            "Communities, invitations and participation.",
        ),
        ServiceSpec(
            "integration",
            "HabitLoop Integration Service",
            8004,
            "integration",
            "Wearable / partner event ingestion.",
        ),
        ServiceSpec(
            "analytics",
            "HabitLoop Analytics Service",
            8005,
            None,
            "Completion trends, cohort insights and streaks (DynamoDB projection).",
        ),
        ServiceSpec(
            "recommendation",
            "HabitLoop Recommendation Service",
            8006,
            "recommendation",
            "Frequency and timing optimization.",
        ),
    )
}


class ServiceSettings(BaseSettings):
    """Runtime settings. Every field can be overridden with an ``HL_<NAME>`` variable."""

    model_config = SettingsConfigDict(env_prefix="HL_", extra="ignore")

    env: str = "local"  # local | test | aws  (anything else is rejected by the guard)
    log_level: str = "INFO"
    db_url: str | None = None  # SQLAlchemy URL, service-specific role
    migrator_db_url: str | None = None  # only used by Alembic
    dynamodb_endpoint: str | None = None  # local emulator endpoint (analytics)
    dynamodb_table: str = "habitloop-analytics"
    version: str = "0.1.0"
    # --- token verification (every service); the signing key is only configured on the User Service
    jwt_public_key_pem: SecretStr | None = None
    jwt_public_key_file: str | None = None
    jwt_issuer: str = "habitloop-user"
    jwt_audience: str = "habitloop-api"
