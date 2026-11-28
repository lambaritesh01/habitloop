"""Readiness checks that reflect real dependencies (never report healthy when unreachable)."""

from __future__ import annotations

import logging
from collections.abc import Callable

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import ServiceSettings

log = logging.getLogger("habitloop.checks")
ReadinessCheck = Callable[[], bool]


def make_engine(url: str) -> Engine:
    """Small pool, short connect timeout; creating the engine does not connect."""
    return create_engine(
        url,
        pool_size=2,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 2},
    )


def database_check(settings: ServiceSettings) -> ReadinessCheck:
    holder: dict[str, Engine] = {}

    def check() -> bool:
        if not settings.db_url:
            return False
        try:
            engine = holder.setdefault("engine", make_engine(settings.db_url))
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except Exception as exc:
            log.warning("database not ready", extra={"error_type": type(exc).__name__})
            return False

    return check


def dynamodb_check(settings: ServiceSettings) -> ReadinessCheck:
    def check() -> bool:
        from .guard import cloud_mode

        if cloud_mode() and not settings.dynamodb_endpoint:
            try:  # cloud: the real table must be describable (task role)
                import os

                import boto3
                from botocore.config import Config

                boto3.client(
                    "dynamodb",
                    region_name=os.environ.get("AWS_REGION", "us-east-1"),
                    config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
                ).describe_table(
                    TableName=os.environ.get("HL_DYNAMODB_TABLE", "habitloop-analytics")
                )
                return True
            except Exception as exc:
                log.warning("dynamodb not ready", extra={"error_type": type(exc).__name__})
                return False
        if not settings.dynamodb_endpoint:
            return False
        try:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "dynamodb",
                endpoint_url=settings.dynamodb_endpoint,
                region_name="us-east-1",
                aws_access_key_id="local",
                aws_secret_access_key="local",  # noqa: S106
                config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
            )
            client.list_tables(Limit=1)
            return True
        except Exception as exc:
            log.warning("dynamodb not ready", extra={"error_type": type(exc).__name__})
            return False

    return check
