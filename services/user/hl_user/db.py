"""Database access for the User Service (runtime role ``svc_user``; never the migrator)."""

from __future__ import annotations

import logging
from contextlib import AbstractContextManager

from habitloop_common.auth import Principal
from habitloop_common.db_iam import attach_iam_auth, iam_auth_enabled
from habitloop_common.tenancy import system_transaction, tenant_transaction
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

log = logging.getLogger("habitloop.user.db")


class Database:
    def __init__(self, url: str, *, pool_size: int = 2, max_overflow: int = 2) -> None:
        self.engine: Engine = create_engine(
            url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 2},
        )
        if (
            iam_auth_enabled()
        ):  # cloud mode only: a signed RDS IAM token instead of a stored password
            import os

            attach_iam_auth(
                self.engine,
                region=os.environ.get("AWS_REGION")
                or os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            )

    def tenant(self, principal: Principal) -> AbstractContextManager[Connection]:
        """Transaction with the caller's tenant context (RLS-scoped)."""
        return tenant_transaction(self.engine, principal)

    def system(self) -> AbstractContextManager[Connection]:
        """Transaction without tenant context: bootstrap functions only."""
        return system_transaction(self.engine)

    def ready(self) -> bool:
        """True only if the database is reachable AND the User Service schema has been migrated."""
        try:
            with self.engine.connect() as conn:
                return bool(
                    conn.execute(text("SELECT to_regclass('users.tenants') IS NOT NULL")).scalar()
                )
        except Exception as exc:
            log.warning("database not ready", extra={"error_type": type(exc).__name__})
            return False

    def dispose(self) -> None:
        self.engine.dispose()
