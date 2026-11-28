"""Generic runtime database wrapper (small pool, tenant-scoped or system transactions)."""

from __future__ import annotations

import logging
import os
from contextlib import AbstractContextManager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from .auth import Principal
from .db_iam import attach_iam_auth, iam_auth_enabled
from .tenancy import system_transaction, tenant_transaction

log = logging.getLogger("habitloop.database")


class Database:
    def __init__(
        self, url: str, required_relation: str, *, pool_size: int = 4, max_overflow: int = 4
    ) -> None:
        self._required_relation = required_relation
        self.engine: Engine = create_engine(
            url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            # UTC session: timestamps come back in UTC regardless of the server's default zone
            connect_args={"connect_timeout": 2, "options": "-c timezone=UTC"},
        )
        if (
            iam_auth_enabled()
        ):  # cloud mode only (HL_DB_IAM_AUTH=1): token instead of a stored password
            attach_iam_auth(
                self.engine,
                region=os.environ.get("AWS_REGION")
                or os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
            )

    def tenant(self, principal: Principal) -> AbstractContextManager[Connection]:
        """Transaction with the caller's verified tenant/user/role context applied."""
        return tenant_transaction(self.engine, principal)

    def system(self) -> AbstractContextManager[Connection]:
        """Transaction with no caller context (maintenance functions only)."""
        return system_transaction(self.engine)

    def ready(self) -> bool:
        """Reachable AND the service schema has been migrated."""
        try:
            with self.engine.connect() as conn:
                return bool(
                    conn.execute(
                        text("SELECT to_regclass(:rel) IS NOT NULL"),
                        {"rel": self._required_relation},
                    ).scalar()
                )
        except Exception as exc:
            log.warning("database not ready", extra={"error_type": type(exc).__name__})
            return False

    def dispose(self) -> None:
        self.engine.dispose()
