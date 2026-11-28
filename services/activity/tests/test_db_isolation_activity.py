"""Row-level security, privileges and function confinement for the Activity schema (real PostgreSQL).

Trust boundary: these tests prove that the runtime role is confined by the database even when the
application misbehaves (a missing filter, injection). They do NOT claim protection against a fully
compromised application holding the role's credentials: such an attacker can set any context.
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration
TABLES = ("habits", "habit_schedule_versions", "occurrences", "activity_logs")
CONTEXT = text(
    "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true),"
    " set_config('app.role', 'MEMBER', true)"
)
CREATE = (
    "SELECT * FROM activity.create_habit(:name, NULL, 'x', 1, NULL, 'DAILY',"
    " ARRAY[1,2,3,4,5,6,7]::smallint[], '07:00', '21:00', 'Europe/Berlin', DATE '2026-12-05',"
    " TIMESTAMPTZ '2026-12-04 23:00+00', CAST(:rows AS jsonb), 'c', now())"
)
EMPTY_OUTBOX_INSERT = (
    "INSERT INTO activity.outbox (tenant_id, aggregate_type, aggregate_id, event_type, payload, occurred_at)"
    " VALUES (gen_random_uuid(), 'x', gen_random_uuid(), 'x', '{}', now())"
)


def seed(api, tenant=None, role="MEMBER"):
    who = api.person(tenant, role)
    return who, api.create_habit(who, target_value="1")


def visible(conn, table, tenant, user) -> int:
    conn.execute(CONTEXT, {"t": tenant, "u": user})
    return conn.execute(text(f"SELECT count(*) FROM activity.{table}")).scalar_one()


def test_no_context_returns_no_rows_for_every_table(api, svc_engine):
    seed(api)
    with svc_engine.connect() as conn:
        for table in TABLES:
            assert conn.execute(text(f"SELECT count(*) FROM activity.{table}")).scalar_one() == 0, (
                table
            )


def test_empty_or_garbage_context_fails_closed(api, svc_engine):
    seed(api)
    with svc_engine.connect() as conn:
        for tenant, user in (("", ""), ("not-a-uuid", "x")):
            conn.execute(CONTEXT, {"t": tenant, "u": user})
            try:
                n = conn.execute(text("SELECT count(*) FROM activity.habits")).scalar_one()
            except DBAPIError:
                n = 0  # an error is also closed
            conn.rollback()
            assert n == 0


def test_rows_are_scoped_by_tenant_and_by_user(api, svc_engine):
    owner, habit = seed(api)
    api.log(owner, habit["id"])  # so that activity_logs has a row too
    colleague, _ = seed(api, owner.tenant_id)
    stranger, _ = seed(api)
    with svc_engine.connect() as conn:
        for table in TABLES:
            assert visible(conn, table, owner.tenant_id, owner.user_id) >= 1, table
            conn.rollback()
        assert (
            visible(conn, "habits", owner.tenant_id, owner.user_id) == 1
        )  # own, not the colleague's
        conn.rollback()
        assert (
            visible(conn, "habits", stranger.tenant_id, owner.user_id) == 0
        )  # same user id, other tenant
        conn.rollback()
        assert visible(conn, "habits", owner.tenant_id, stranger.user_id) == 0
        conn.rollback()
        conn.execute(CONTEXT, {"t": colleague.tenant_id, "u": colleague.user_id})
        found = conn.execute(
            text("SELECT count(*) FROM activity.habits WHERE id = :h"), {"h": habit["id"]}
        )
        assert found.scalar_one() == 0


def test_the_runtime_role_has_no_direct_write_access_and_cannot_read_the_outbox(api, svc_engine):
    owner, habit = seed(api)
    statements = [
        f"INSERT INTO activity.habits (id) VALUES ('{uuid.uuid4()}')",
        f"UPDATE activity.habits SET name = 'hacked' WHERE id = '{habit['id']}'",
        f"DELETE FROM activity.habits WHERE id = '{habit['id']}'",
        "UPDATE activity.occurrences SET status = 'DONE'",
        "DELETE FROM activity.activity_logs",
        "UPDATE activity.habit_schedule_versions SET timezone = 'UTC'",
        "SELECT count(*) FROM activity.outbox",
        EMPTY_OUTBOX_INSERT,
        "TRUNCATE activity.habits",
        "CREATE TABLE activity.evil (id int)",
        "CREATE TABLE public.evil (id int)",
    ]
    with svc_engine.connect() as conn:
        for sql in statements:
            conn.execute(CONTEXT, {"t": owner.tenant_id, "u": owner.user_id})
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
            conn.rollback()


def test_functions_refuse_to_run_without_a_context(svc_engine):
    with svc_engine.connect() as conn:
        with pytest.raises(DBAPIError) as caught:
            conn.execute(text(CREATE), {"name": "n", "rows": "[]"})
        assert getattr(caught.value.orig, "sqlstate", None) == "HL200"


def test_function_identity_comes_from_the_context_never_from_parameters(
    api, svc_engine, migrator_engine
):
    me = api.person()
    other = api.person()
    with svc_engine.begin() as conn:
        conn.execute(CONTEXT, {"t": me.tenant_id, "u": me.user_id})
        row = conn.execute(text(CREATE), {"name": "mine", "rows": "[]"}).one()
    try:
        with migrator_engine.connect() as conn:
            tenant, user = conn.execute(
                text("SELECT tenant_id, user_id FROM activity.habits WHERE id = :h"),
                {"h": row.out_habit_id},
            ).one()
        assert (str(tenant), str(user)) == (me.tenant_id, me.user_id)
        assert str(user) != other.user_id
    finally:
        with migrator_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM activity.outbox WHERE tenant_id = :t"), {"t": me.tenant_id}
            )
            conn.execute(
                text("DELETE FROM activity.habits WHERE tenant_id = :t"), {"t": me.tenant_id}
            )


def test_functions_cannot_touch_another_users_habit_even_with_its_id(api, svc_engine):
    owner, habit = seed(api)
    intruder = api.person(owner.tenant_id)
    with svc_engine.connect() as conn:
        conn.execute(CONTEXT, {"t": intruder.tenant_id, "u": intruder.user_id})
        with pytest.raises(DBAPIError) as caught:
            conn.execute(
                text("SELECT * FROM activity.archive_habit(CAST(:h AS uuid), 'c', now())"),
                {"h": habit["id"]},
            )
        assert getattr(caught.value.orig, "sqlstate", None) == "HL204"


def test_pooled_connections_do_not_leak_context(api, svc_engine):
    owner, _ = seed(api)
    with svc_engine.connect() as conn:
        with conn.begin():
            assert visible(conn, "habits", owner.tenant_id, owner.user_id) == 1
        with (
            conn.begin()
        ):  # same connection, new transaction: the transaction-local context is gone
            assert conn.execute(text("SELECT count(*) FROM activity.habits")).scalar_one() == 0
            assert conn.execute(
                text("SELECT current_setting('app.tenant_id', true)")
            ).scalar_one() in ("", None)


def test_the_runtime_role_is_unprivileged(migrator_engine):
    with migrator_engine.connect() as conn:
        attrs = conn.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication, rolcanlogin"
                " FROM pg_roles WHERE rolname = 'svc_activity'"
            )
        ).one()
    assert tuple(attrs) == (False, False, False, False, False, True)


def test_rls_is_enabled_and_forced_on_every_table(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'activity' AND c.relkind = 'r' AND c.relname <> 'alembic_version'"
            )
        ).all()
    assert {r.relname for r in rows} >= set(TABLES) | {"outbox"}
    assert all(r.relrowsecurity and r.relforcerowsecurity for r in rows), rows


def test_only_the_service_role_can_execute_activity_functions(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, has_function_privilege('public', p.oid, 'EXECUTE') AS pub,"
                " has_function_privilege('svc_activity', p.oid, 'EXECUTE') AS svc,"
                " has_function_privilege('svc_user', p.oid, 'EXECUTE') AS other, p.prosecdef"
                " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'activity'"
            )
        ).all()
    assert rows
    for r in rows:
        assert not r.pub, r.proname  # PUBLIC execute is revoked everywhere
        assert not r.other, r.proname  # the User Service role cannot call Activity functions
    public_api = {r.proname for r in rows if r.svc}
    assert {"create_habit", "log_activity", "add_schedule_version", "mark_missed"} <= public_api
    assert "_emit" not in public_api  # internal helpers are not callable by the runtime role
    # cross-tenant maintenance and outbox relay functions are NOT part of the API role's surface
    for restricted in ("materialize_occurrences", "list_materialization_targets", "close_overdue"):
        assert restricted not in public_api, restricted
    assert not {n for n in public_api if n.startswith("relay_")}
    for r in rows:
        if r.proname in public_api and r.proname not in ("ctx_tenant", "ctx_user"):
            assert r.prosecdef, r.proname


def test_definer_functions_pin_their_search_path(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
                " WHERE n.nspname = 'activity' AND p.prosecdef"
            )
        ).all()
    assert rows
    for name, config in rows:
        assert config and any(c.startswith("search_path=") for c in config), name


def test_other_service_roles_cannot_touch_the_activity_schema():
    url = os.environ.get("HL_TEST_DB_URL_USER")
    if not url:
        pytest.skip("user-service role URL not provided")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            for sql in (
                "SELECT 1 FROM activity.habits",
                "SELECT activity.ctx_tenant()",
                "SELECT * FROM activity.outbox",
            ):
                with pytest.raises(ProgrammingError, match="permission denied"):
                    conn.execute(text(sql))
                conn.rollback()
    finally:
        engine.dispose()


def test_the_activity_role_cannot_read_other_service_schemas(svc_engine):
    with svc_engine.connect() as conn:
        for sql in (
            "SELECT 1 FROM users.users",
            "SELECT 1 FROM challenge.challenges",
            "SELECT 1 FROM integration.connections",
        ):
            with pytest.raises(DBAPIError):
                conn.execute(text(sql))
            conn.rollback()


def test_maintenance_and_relay_functions_belong_to_their_own_roles(migrator_engine):
    with migrator_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, has_function_privilege('svc_scheduler', p.oid, 'EXECUTE') AS sched,"
                " has_function_privilege('svc_relay', p.oid, 'EXECUTE') AS relay,"
                " has_function_privilege('svc_challenge_worker', p.oid, 'EXECUTE') AS worker,"
                " has_function_privilege('svc_challenge', p.oid, 'EXECUTE') AS challenge"
                " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'activity'"
            )
        ).all()
    by_name = {r.proname: r for r in rows}
    for name in ("materialize_occurrences", "list_materialization_targets", "close_overdue"):
        assert by_name[name].sched and not by_name[name].relay, name
    for name in ("relay_claim", "relay_ack", "relay_fail", "relay_status"):
        assert by_name[name].relay and not by_name[name].sched, name
    for r in rows:
        assert not r.worker and not r.challenge, (
            r.proname
        )  # no other service role runs Activity functions


def test_the_api_role_cannot_run_cross_tenant_maintenance(svc_engine):
    with svc_engine.connect() as conn:
        for sql in (
            "SELECT activity.close_overdue(now(), 'x')",
            "SELECT * FROM activity.list_materialization_targets(now())",
            "SELECT activity.materialize_occurrences(gen_random_uuid(), '[]'::jsonb)",
            "SELECT * FROM activity.relay_claim(10, now())",
        ):
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
            conn.rollback()


def test_the_scheduler_and_relay_roles_have_no_table_access(db_urls):
    import os

    from sqlalchemy import create_engine

    for var in ("HL_TEST_DB_URL_SCHEDULER", "HL_TEST_DB_URL_RELAY"):
        url = os.environ.get(var)
        if not url:
            pytest.skip(f"{var} not provided")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                for sql in (
                    "SELECT 1 FROM activity.habits",
                    "SELECT 1 FROM activity.outbox",
                    "SELECT 1 FROM challenge.inbox",
                ):
                    with pytest.raises(ProgrammingError, match="permission denied"):
                        conn.execute(text(sql))
                    conn.rollback()
        finally:
            engine.dispose()
