"""Alembic environment helper: one migration history per service, kept in its own schema."""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import create_engine, text

from .db_iam import attach_iam_auth, iam_auth_enabled


def run_alembic_env(context: Any, schema: str) -> None:
    """Call from each service's ``alembic/env.py``.

    Connects as the ``migrator`` role (``HL_MIGRATOR_DB_URL``) and stores the version table in the
    service's own schema, so services never share a migration history.
    """
    if context.is_offline_mode():
        raise RuntimeError("Offline migrations are not supported; use an online connection.")
    url = os.environ.get("HL_MIGRATOR_DB_URL")
    if not url:
        raise RuntimeError("HL_MIGRATOR_DB_URL is not set (run scripts/dev/migrate.ps1).")
    engine = create_engine(url, connect_args={"connect_timeout": 30})
    if (
        iam_auth_enabled()
    ):  # cloud mode only: the migrator role signs an RDS IAM token instead of using a password
        attach_iam_auth(
            engine,
            region=os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        )
    with engine.connect() as connection:
        connection.execute(text(f'SET search_path TO "{schema}"'))
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema=schema,
        )
        with context.begin_transaction():
            context.run_migrations()
        connection.commit()
        _lock_down_version_table(connection, schema)
        connection.commit()
    engine.dispose()


def _lock_down_version_table(connection: Any, schema: str) -> None:
    """Least privilege on migration bookkeeping (Phase 4 hardening).

    Whatever a service migration granted on "every table of the schema", the Alembic version table
    is the migrator's alone: no runtime API role, background-job role or PUBLIC may read or alter
    migration history. Idempotent, and a no-op when the table does not exist (e.g. after a
    downgrade to base). Revokes only; it never grants anything.
    """
    if not schema.isidentifier():
        raise ValueError(f"unsafe schema name: {schema!r}")
    table = f"{schema}.alembic_version"
    exists = connection.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}).scalar()
    if not exists:
        return
    connection.execute(text(f'REVOKE ALL ON TABLE "{schema}".alembic_version FROM PUBLIC'))
    roles = connection.execute(
        text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'svc\\_%' ORDER BY 1")
    ).scalars()
    for role in list(roles):
        connection.execute(text(f'REVOKE ALL ON TABLE "{schema}".alembic_version FROM "{role}"'))
