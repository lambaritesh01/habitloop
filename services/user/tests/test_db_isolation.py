"""Database-layer isolation evidence, using the real runtime role (svc_user) over raw SQL."""

from __future__ import annotations

import uuid

import pytest
from habitloop_common.auth import Principal
from habitloop_common.tenancy import system_transaction, tenant_transaction
from hl_user.db import Database
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration
OTHER_SCHEMAS = ("activity", "challenge", "integration", "recommendation")


def _ctx(conn, tenant: str | None, user: str | None = None, role: str | None = None) -> None:
    conn.execute(
        text(
            "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true),"
            " set_config('app.role', :r, true)"
        ),
        {"t": tenant or "", "u": user or "", "r": role or ""},
    )


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


@pytest.fixture
def world(api):
    a_admin = api.register_admin("DB Alpha")
    a_member = api.register_member(api.invite(a_admin))
    b_admin = api.register_admin("DB Bravo")
    api.invite(a_admin)  # an invitation row inside tenant A
    return a_admin, a_member, b_admin


def test_without_tenant_context_every_tenant_table_is_empty(svc_engine, world):
    with svc_engine.begin() as conn:
        for table in ("users.tenants", "users.users", "users.tenant_invitations"):
            assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0, table


def test_empty_string_context_also_fails_closed(svc_engine, world):
    with svc_engine.begin() as conn:
        _ctx(conn, "")
        assert conn.execute(text("SELECT count(*) FROM users.users")).scalar_one() == 0


def test_rows_are_scoped_to_the_context_tenant(svc_engine, world):
    a_admin, a_member, b_admin = world
    with svc_engine.begin() as conn:
        _ctx(conn, a_admin.tenant_id, a_admin.user_id, "TENANT_ADMIN")
        ids = {str(r[0]) for r in conn.execute(text("SELECT id FROM users.users"))}
        tenants = {str(r[0]) for r in conn.execute(text("SELECT id FROM users.tenants"))}
    assert ids == {a_admin.user_id, a_member.user_id} and tenants == {a_admin.tenant_id}
    with svc_engine.begin() as conn:
        _ctx(conn, b_admin.tenant_id, b_admin.user_id, "TENANT_ADMIN")
        ids = {str(r[0]) for r in conn.execute(text("SELECT id FROM users.users"))}
    assert ids == {b_admin.user_id}


def test_context_for_one_tenant_cannot_read_a_specific_row_of_another(svc_engine, world):
    a_admin, _, b_admin = world
    with svc_engine.begin() as conn:
        _ctx(conn, b_admin.tenant_id, b_admin.user_id, "TENANT_ADMIN")
        row = conn.execute(
            text("SELECT id FROM users.users WHERE id = :u"), {"u": a_admin.user_id}
        ).first()
    assert row is None


def test_cross_tenant_invitation_insert_is_blocked_by_rls(svc_engine, world):
    a_admin, _, b_admin = world
    with pytest.raises(DBAPIError) as exc, svc_engine.begin() as conn:
        _ctx(conn, b_admin.tenant_id, b_admin.user_id, "TENANT_ADMIN")
        conn.execute(
            text(
                "INSERT INTO users.tenant_invitations (tenant_id, token_hash, created_by)"
                " VALUES (:t, :h, :u)"
            ),
            {"t": a_admin.tenant_id, "h": "c" * 64, "u": a_admin.user_id},
        )
    # The BEFORE INSERT trigger runs ahead of the RLS WITH CHECK; either layer may reject first.
    assert _sqlstate(exc.value) in ("HL011", "42501")


def test_member_role_context_can_neither_create_nor_read_invitations(svc_engine, world):
    a_admin, a_member, _ = world
    with svc_engine.begin() as conn:
        _ctx(conn, a_admin.tenant_id, a_admin.user_id, "TENANT_ADMIN")
        assert conn.execute(text("SELECT count(*) FROM users.tenant_invitations")).scalar_one() >= 1
    with svc_engine.begin() as conn:
        _ctx(conn, a_member.tenant_id, a_member.user_id, "MEMBER")
        assert conn.execute(text("SELECT count(*) FROM users.tenant_invitations")).scalar_one() == 0
    with pytest.raises(DBAPIError) as exc, svc_engine.begin() as conn:
        _ctx(conn, a_member.tenant_id, a_member.user_id, "MEMBER")
        conn.execute(
            text(
                "INSERT INTO users.tenant_invitations (tenant_id, token_hash, created_by)"
                " VALUES (:t, :h, :u)"
            ),
            {"t": a_member.tenant_id, "h": "d" * 64, "u": a_admin.user_id},
        )
    # created_by is a genuine admin (trigger passes), so the RLS policy on the caller's role is
    # the only barrier: new row violates row-level security policy
    assert _sqlstate(exc.value) == "42501"


def test_a_forged_admin_claim_is_still_stopped_by_the_database_trigger(svc_engine, world):
    a_admin, a_member, _ = world
    with pytest.raises(DBAPIError) as exc, svc_engine.begin() as conn:
        _ctx(conn, a_admin.tenant_id, a_member.user_id, "TENANT_ADMIN")  # claims admin; is a member
        conn.execute(
            text(
                "INSERT INTO users.tenant_invitations (tenant_id, token_hash, created_by)"
                " VALUES (:t, :h, :u)"
            ),
            {"t": a_admin.tenant_id, "h": "e" * 64, "u": a_member.user_id},
        )
    assert _sqlstate(exc.value) == "HL011"


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE users.users SET display_name = 'hacked'",
        "DELETE FROM users.users",
        "INSERT INTO users.tenants (name, slug) VALUES ('x', 'x-x')",
        "UPDATE users.tenants SET name = 'hacked'",
        "DELETE FROM users.tenant_invitations",
        "UPDATE users.tenant_invitations SET redeemed_at = now()",
        "SELECT password_hash FROM users.users",
        "SELECT failed_login_count, locked_until FROM users.users",
        "SELECT token_hash FROM users.tenant_invitations",
        "SELECT email_normalized FROM users.users",
        "TRUNCATE users.users",
        "ALTER TABLE users.users DISABLE ROW LEVEL SECURITY",
        "CREATE TABLE users.sneaky (id int)",
        "CREATE TABLE public.sneaky (id int)",
        "SET ROLE migrator",
    ],
)
def test_runtime_role_lacks_privileges_that_would_bypass_isolation(svc_engine, world, statement):
    a_admin, _, _ = world
    with pytest.raises(ProgrammingError) as exc, svc_engine.begin() as conn:
        _ctx(conn, a_admin.tenant_id, a_admin.user_id, "TENANT_ADMIN")
        conn.execute(text(statement))
    assert _sqlstate(exc.value) == "42501", statement  # permission denied / must be owner


def test_row_security_cannot_be_switched_off_by_the_runtime_role(svc_engine, world):
    a_admin, _, _ = world
    with pytest.raises(DBAPIError), svc_engine.begin() as conn:
        _ctx(conn, a_admin.tenant_id, a_admin.user_id, "TENANT_ADMIN")
        conn.execute(text("SET row_security = off"))
        conn.execute(text("SELECT count(*) FROM users.users"))  # errors instead of bypassing


def test_runtime_role_has_no_dangerous_attributes_and_owns_nothing(svc_engine):
    with svc_engine.connect() as conn:
        attrs = conn.execute(
            text(
                "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication"
                " FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        assert attrs == (False, False, False, False, False)
        owned = conn.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner"
                " WHERE r.rolname = current_user AND c.relnamespace::regnamespace::text"
                " NOT IN ('pg_catalog', 'information_schema', 'pg_toast')"
            )
        ).scalar_one()
        assert owned == 0
        owners = {
            r[0]
            for r in conn.execute(
                text("SELECT tableowner FROM pg_tables WHERE schemaname = 'users'")
            )
        }
        assert owners == {"migrator"}


def test_row_level_security_is_enabled_and_forced_on_every_user_table(svc_engine):
    with svc_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class"
                " WHERE relnamespace = 'users'::regnamespace AND relkind = 'r' AND relname <> 'alembic_version'"
            )
        ).all()
    assert {r[0] for r in rows} == {"tenants", "users", "tenant_invitations"}
    assert all(r[1] and r[2] for r in rows), rows


@pytest.mark.parametrize("schema", OTHER_SCHEMAS)
def test_cross_schema_access_is_rejected(svc_engine, schema):
    with svc_engine.connect() as conn:
        assert not conn.execute(
            text("SELECT has_schema_privilege(current_user, :s, 'USAGE')"), {"s": schema}
        ).scalar_one()
    with pytest.raises(ProgrammingError) as exc, svc_engine.begin() as conn:
        conn.execute(text(f"SELECT 1 FROM {schema}.alembic_version"))
    assert _sqlstate(exc.value) == "42501"


def test_bootstrap_functions_are_not_public_and_only_the_user_role_may_run_them(svc_engine):
    with svc_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, has_function_privilege('svc_user', p.oid, 'EXECUTE'),"
                " has_function_privilege('svc_activity', p.oid, 'EXECUTE'), p.prosecdef"
                " FROM pg_proc p WHERE p.pronamespace = 'users'::regnamespace"
                " AND p.proname IN ('auth_get_login', 'auth_record_login', 'register_new_tenant',"
                " 'register_with_invitation')"
            )
        ).all()
    assert len(rows) == 4
    for name, user_can, other_can, definer in rows:
        assert user_can and not other_can and definer, name


def test_other_services_cannot_call_the_user_bootstrap_functions():
    import os

    url = os.environ.get("HL_TEST_DB_URL_ACTIVITY")
    if not url:
        pytest.skip("activity role URL not provided")
    engine = create_engine(url)
    try:
        with pytest.raises(ProgrammingError) as exc, engine.begin() as conn:
            conn.execute(text("SELECT users.auth_get_login('someone@example.test')"))
        assert _sqlstate(exc.value) == "42501"
    finally:
        engine.dispose()


def test_pooled_connections_never_carry_tenant_context_between_requests(db_urls, world):
    a_admin, _, b_admin = world
    engine = create_engine(db_urls[1], pool_size=1, max_overflow=0)  # force connection reuse
    try:
        pa = Principal(
            uuid.UUID(a_admin.user_id), uuid.UUID(a_admin.tenant_id), "TENANT_ADMIN", "t"
        )
        pb = Principal(
            uuid.UUID(b_admin.user_id), uuid.UUID(b_admin.tenant_id), "TENANT_ADMIN", "t"
        )
        with tenant_transaction(engine, pa) as conn:
            pid_a = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert {str(r[0]) for r in conn.execute(text("SELECT id FROM users.tenants"))} == {
                a_admin.tenant_id
            }
        with system_transaction(engine) as conn:  # next request, no context, SAME connection
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid_a
            leaked = conn.execute(
                text("SELECT current_setting('app.tenant_id', true)")
            ).scalar_one()
            assert leaked in (None, "")
            assert conn.execute(text("SELECT count(*) FROM users.users")).scalar_one() == 0
        with pytest.raises(RuntimeError), tenant_transaction(engine, pa) as conn:  # failing request
            conn.execute(text("SELECT 1"))
            raise RuntimeError("boom")
        with tenant_transaction(engine, pb) as conn:  # other tenant on the same connection
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid_a
            assert {str(r[0]) for r in conn.execute(text("SELECT id FROM users.tenants"))} == {
                b_admin.tenant_id
            }
        with system_transaction(engine) as conn:
            assert conn.execute(text("SELECT count(*) FROM users.users")).scalar_one() == 0
    finally:
        engine.dispose()


def test_database_wrapper_applies_context_per_transaction(db_urls, world):
    a_admin, _, b_admin = world
    db = Database(db_urls[1], pool_size=1, max_overflow=0)
    try:
        seen = []
        for acct in (a_admin, b_admin, a_admin):
            p = Principal(uuid.UUID(acct.user_id), uuid.UUID(acct.tenant_id), "TENANT_ADMIN", "t")
            with db.tenant(p) as conn:
                seen.append({str(r[0]) for r in conn.execute(text("SELECT id FROM users.tenants"))})
        assert seen == [{a_admin.tenant_id}, {b_admin.tenant_id}, {a_admin.tenant_id}]
    finally:
        db.dispose()
