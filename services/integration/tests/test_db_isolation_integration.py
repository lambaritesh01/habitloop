"""Database isolation for the Integration schema and the trusted Activity logging path (real roles, real RLS)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

pytestmark = pytest.mark.integration
TABLES = ("partners", "connections", "raw_events", "outbox")
API_FUNCTIONS = {
    "ctx_tenant", "ctx_user", "create_connection", "map_habit", "disconnect_connection",
    "ingest_get_connection", "ingest_event",
}  # fmt: skip
WORKER_FUNCTIONS = {
    "worker_get_event",
    "worker_record_outcome",
    "worker_record_failure",
    "worker_replay",
    "worker_status",
}
RELAY_FUNCTIONS = {"relay_claim", "relay_ack", "relay_fail", "relay_status", "relay_low_watermark"}
CTX = text("SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)")


@pytest.fixture
def engines(urls):
    made = {
        k: create_engine(urls[k])
        for k in ("integration", "worker", "relay", "migrator", "activity")
    }
    yield made
    for e in made.values():
        e.dispose()


def test_rls_is_enabled_and_forced_on_every_integration_table(engines):
    with engines["migrator"].connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'integration' AND c.relkind = 'r' AND c.relname <> 'alembic_version'"
            )
        ).all()
    assert {r.relname for r in rows} == set(TABLES)
    assert all(r.relrowsecurity and r.relforcerowsecurity for r in rows), rows


def test_function_privileges_match_the_documented_access_paths(engines):
    with engines["migrator"].connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig, has_function_privilege('public', p.oid, 'EXECUTE') AS pub,"
                " has_function_privilege('svc_integration', p.oid, 'EXECUTE') AS api,"
                " has_function_privilege('svc_relay', p.oid, 'EXECUTE') AS relay,"
                " has_function_privilege('svc_integration_worker', p.oid, 'EXECUTE') AS worker,"
                " has_function_privilege('svc_user', p.oid, 'EXECUTE') AS u, has_function_privilege('svc_activity', p.oid, 'EXECUTE') AS a,"
                " has_function_privilege('svc_challenge', p.oid, 'EXECUTE') AS c, has_function_privilege('svc_challenge_worker', p.oid, 'EXECUTE') AS cw,"
                " has_function_privilege('svc_scheduler', p.oid, 'EXECUTE') AS s"
                " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'integration'"
            )
        ).all()
    assert {r.proname for r in rows if r.api} == API_FUNCTIONS
    assert {r.proname for r in rows if r.worker} == WORKER_FUNCTIONS
    assert {r.proname for r in rows if r.relay} == RELAY_FUNCTIONS
    for r in rows:
        assert not r.pub, r.proname
        assert not (r.u or r.a or r.c or r.cw or r.s), (
            r.proname
        )  # no other service touches this schema
        if (r.api or r.relay or r.worker) and r.proname not in ("ctx_tenant", "ctx_user"):
            assert r.prosecdef and any(c.startswith("search_path=") for c in (r.proconfig or [])), (
                r.proname
            )


def test_the_trusted_activity_logging_path_is_executable_only_by_the_integration_worker(engines):
    with engines["migrator"].connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.proname, has_function_privilege('svc_integration_worker', p.oid, 'EXECUTE') AS worker,"
                " has_function_privilege('svc_integration', p.oid, 'EXECUTE') AS api,"
                " has_function_privilege('svc_activity', p.oid, 'EXECUTE') AS activity_api,"
                " has_function_privilege('svc_relay', p.oid, 'EXECUTE') AS relay, has_function_privilege('svc_scheduler', p.oid, 'EXECUTE') AS sch,"
                " has_function_privilege('public', p.oid, 'EXECUTE') AS pub"
                " FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'activity'"
            )
        ).all()
    by_name = {r.proname: r for r in rows}
    apply = by_name["apply_integration_log"]
    assert apply.worker and not (
        apply.api or apply.activity_api or apply.relay or apply.sch or apply.pub
    )
    assert {r.proname for r in rows if r.worker} == {
        "apply_integration_log"
    }  # nothing else in Activity
    assert not by_name["relay_low_watermark"].worker and by_name["relay_low_watermark"].relay


@pytest.mark.parametrize("role", ["worker", "relay"])
def test_background_roles_have_no_table_privileges(engines, role):
    with engines[role].connect() as conn:
        for schema, table in [("integration", t) for t in TABLES] + [
            ("activity", "activity_logs"),
            ("activity", "occurrences"),
            ("activity", "habits"),
        ]:
            for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert not conn.execute(
                    text(f"SELECT has_table_privilege(current_user, '{schema}.{table}', '{priv}')")
                ).scalar_one(), (role, table, priv)


def test_the_api_role_cannot_read_the_outbox_or_write_any_table(engines, world):
    me = world.person()
    _conn, _ = world.mapped(me)
    with engines["integration"].connect() as c:
        c.execute(CTX, {"t": me.tenant_id, "u": me.user_id})
        with pytest.raises(ProgrammingError, match="permission denied"):
            c.execute(text("SELECT * FROM integration.outbox"))
        c.rollback()
        for sql in (
            "INSERT INTO integration.connections (tenant_id, user_id, partner_code, created_at) VALUES (gen_random_uuid(), gen_random_uuid(), 'habitloop-connect', now())",
            "UPDATE integration.connections SET status = 'REVOKED'", "DELETE FROM integration.raw_events",
            "UPDATE integration.partners SET status = 'DISABLED'", "TRUNCATE integration.raw_events",
            "CREATE TABLE integration.evil (x int)", "SELECT * FROM activity.habits", "SELECT * FROM challenge.participations",
        ):  # fmt: skip
            c.execute(CTX, {"t": me.tenant_id, "u": me.user_id})
            with pytest.raises(ProgrammingError, match="permission denied"):
                c.execute(text(sql))
            c.rollback()


def test_runtime_reads_are_scoped_by_tenant_and_user_and_fail_closed(engines, world):
    a, colleague, b = world.person(), None, world.person()
    colleague = world.person(a.tenant_id)
    conn_a, _ = world.mapped(a)
    world.send(conn_a)
    world.mapped(b)
    q = text("SELECT count(*) FROM integration.connections")
    with engines["integration"].connect() as c:
        assert c.execute(q).scalar_one() == 0  # no context -> no rows
        c.rollback()
        for who, expected in ((a, 1), (colleague, 0), (b, 1)):
            c.execute(CTX, {"t": who.tenant_id, "u": who.user_id})
            assert c.execute(q).scalar_one() == expected
            c.rollback()
        c.execute(
            CTX, {"t": a.tenant_id, "u": colleague.user_id}
        )  # same tenant, another user's identity
        assert c.execute(text("SELECT count(*) FROM integration.raw_events")).scalar_one() == 0
        c.rollback()
        c.execute(CTX, {"t": "not-a-uuid", "u": a.user_id})
        with pytest.raises(DBAPIError):  # garbage context fails closed
            c.execute(q)
        c.rollback()
        c.execute(CTX, {"t": a.tenant_id, "u": a.user_id})
        c.commit()
        assert (
            c.execute(q).scalar_one() == 0
        )  # a pooled connection never carries the previous context


def test_user_functions_fail_closed_without_context_and_ingest_binds_identity_to_the_connection(
    engines, world
):
    with engines["integration"].begin() as c:
        with pytest.raises(DBAPIError) as exc:
            c.execute(
                text("SELECT * FROM integration.create_connection('habitloop-connect', now())")
            )
        assert exc.value.orig.sqlstate == "HL400"
    me, other = world.person(), world.person()
    conn, habit = world.mapped(me)
    with engines["integration"].begin() as c:
        row = c.execute(text("SELECT * FROM integration.ingest_event(CAST(:c AS uuid), 'evt-iso-0001', CAST(:p AS jsonb), :h, now(), 'corr')"),
                        {"c": conn["id"], "p": '{"event_id":"evt-iso-0001","tenant_id":"' + other.tenant_id + '"}', "h": "a" * 64}).one()  # fmt: skip
    with engines["migrator"].connect() as c:
        stored = c.execute(
            text("SELECT tenant_id, user_id, habit_id FROM integration.raw_events WHERE id = :i"),
            {"i": row[0]},
        ).one()
    assert (str(stored[0]), str(stored[1]), str(stored[2])) == (me.tenant_id, me.user_id, habit)


def test_each_role_is_refused_the_functions_of_the_others(engines):
    cases = {
        "integration": ["SELECT * FROM integration.worker_get_event(gen_random_uuid())", "SELECT integration.worker_replay(gen_random_uuid(), now())",
                        "SELECT * FROM integration.relay_claim(1, now())", "SELECT activity.apply_integration_log(NULL, NULL, NULL, now(), 1, 'k', 'f', NULL, now(), NULL)"],
        "worker": ["SELECT * FROM integration.create_connection('habitloop-connect', now())", "SELECT * FROM integration.ingest_event(gen_random_uuid(), 'e', '{}', 'h', now(), NULL)",
                   "SELECT * FROM integration.relay_claim(1, now())", "SELECT * FROM activity.log_activity(gen_random_uuid(), now(), 1, 'MANUAL', 'k', 'f', NULL, NULL, now(), NULL)",
                   "SELECT * FROM activity.close_overdue(now(), 'x')"],
        "relay": ["SELECT * FROM integration.worker_get_event(gen_random_uuid())", "SELECT * FROM integration.ingest_event(gen_random_uuid(), 'e', '{}', 'h', now(), NULL)",
                  "SELECT activity.apply_integration_log(NULL, NULL, NULL, now(), 1, 'k', 'f', NULL, now(), NULL)"],
        "activity": ["SELECT activity.apply_integration_log(NULL, NULL, NULL, now(), 1, 'k', 'f', NULL, now(), NULL)", "SELECT * FROM integration.worker_status()"],
    }  # fmt: skip
    for role, statements in cases.items():
        with engines[role].connect() as c:
            for sql in statements:
                with pytest.raises(ProgrammingError, match="permission denied"):
                    c.execute(text(sql))
                c.rollback()


def test_the_worker_cannot_log_for_a_habit_that_does_not_belong_to_the_claimed_owner(
    engines, world
):
    me, other = world.person(), world.person()
    habit = world.habit(me)
    with engines["worker"].begin() as c, pytest.raises(DBAPIError) as exc:
        c.execute(text("SELECT * FROM activity.apply_integration_log(CAST(:t AS uuid), CAST(:u AS uuid), CAST(:h AS uuid), now(), 30, 'integration:x-1234', :f, NULL, now(), NULL)"),
                  {"t": other.tenant_id, "u": other.user_id, "h": habit, "f": "a" * 64})  # fmt: skip
    assert exc.value.orig.sqlstate == "HL204"  # habit not found for that tenant/user
    with engines["worker"].begin() as c, pytest.raises(DBAPIError) as exc:
        c.execute(
            text(
                "SELECT * FROM activity.apply_integration_log(NULL, NULL, NULL, now(), 30, 'integration:x-1234', :f, NULL, now(), NULL)"
            ),
            {"f": "a" * 64},
        )
    assert exc.value.orig.sqlstate == "HL200"


def test_the_trusted_logging_function_restores_the_callers_context(engines, world):
    me = world.person()
    habit = world.habit(me)
    with engines["worker"].begin() as c:
        c.execute(text("SELECT set_config('app.tenant_id', 'sentinel', true)"))
        c.execute(text("SELECT * FROM activity.apply_integration_log(CAST(:t AS uuid), CAST(:u AS uuid), CAST(:h AS uuid), TIMESTAMPTZ '2026-12-05 10:00+00', 5, :k, :f, NULL, TIMESTAMPTZ '2026-12-05 10:00+00', NULL)"),
                  {"t": me.tenant_id, "u": me.user_id, "h": habit, "k": f"integration:{uuid.uuid4()}", "f": "a" * 64})  # fmt: skip
        assert (
            c.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar_one()
            == "sentinel"
        )
