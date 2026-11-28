"""Transaction-scoped tenant context for PostgreSQL row-level security (no business logic).

The tenant, user and role are set with ``set_config(..., is_local => true)`` INSIDE the request's
transaction. PostgreSQL discards transaction-local settings at commit/rollback, so a pooled
connection can never carry one request's tenant context into the next. RLS policies fail closed:
with no (or an empty) context a tenant-scoped query returns no rows.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from .auth import Principal

_SET_CONTEXT = text(
    "SELECT set_config('app.tenant_id', :tenant_id, true),"
    " set_config('app.user_id', :user_id, true),"
    " set_config('app.role', :role, true)"
)


@contextmanager
def tenant_transaction(engine: Engine, principal: Principal) -> Iterator[Connection]:
    """One transaction with the caller's tenant context applied (commits on success)."""
    with engine.begin() as conn:
        conn.execute(
            _SET_CONTEXT,
            {
                "tenant_id": str(principal.tenant_id),
                "user_id": str(principal.user_id),
                "role": principal.role,
            },
        )
        yield conn


@contextmanager
def system_transaction(engine: Engine) -> Iterator[Connection]:
    """A transaction with NO tenant context: only for narrowly scoped bootstrap functions
    (login lookup, registration, invitation redemption). Tenant-scoped tables return no rows."""
    with engine.begin() as conn:
        yield conn
