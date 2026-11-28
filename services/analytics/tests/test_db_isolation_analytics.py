"""The Analytics operator's PostgreSQL boundary: only read-only export functions, no tables, nobody else may call them."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration
ACTIVITY_EXPORTS = {"export_scopes", "export_habits", "export_history"}
CHALLENGE_EXPORTS = {"export_challenges", "export_participations", "export_user_participations"}
OTHER_ROLES = ("svc_user", "svc_activity", "svc_challenge", "svc_integration", "svc_recommendation", "svc_relay", "svc_scheduler",
               "svc_challenge_worker", "svc_integration_worker")  # fmt: skip


@pytest.fixture
def migrator(urls):
    engine = create_engine(urls["migrator"])
    yield engine
    engine.dispose()


def has(conn, role: str, schema: str):
    return {
        r.proname
        for r in conn.execute(
            text(
                f"SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s AND has_function_privilege('{role}', p.oid, 'EXECUTE')"
            ),
            {"s": schema},
        )
    }


def test_the_operator_role_executes_exactly_the_export_functions(migrator):
    with migrator.connect() as c:
        assert has(c, "svc_analytics_operator", "activity") == ACTIVITY_EXPORTS
        assert has(c, "svc_analytics_operator", "challenge") == CHALLENGE_EXPORTS
        # no other schema is even reachable: USAGE was never granted (the users schema keeps PUBLIC-executable trigger helpers from
        # Phase 3A, which are unusable without schema USAGE; noted as a limitation)
        for schema in ("integration", "users", "recommendation"):
            assert not c.execute(
                text("SELECT has_schema_privilege('svc_analytics_operator', :s, 'USAGE')"),
                {"s": schema},
            ).scalar_one()
        for schema, names in (("activity", ACTIVITY_EXPORTS), ("challenge", CHALLENGE_EXPORTS)):
            for role in (*OTHER_ROLES, "public"):
                assert not names & has(c, role, schema), (role, schema)  # nobody else may export


def test_export_functions_are_definer_functions_with_a_pinned_search_path_and_the_role_has_no_table_rights(
    migrator,
):
    with migrator.connect() as c:
        rows = c.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname IN ('activity', 'challenge') AND p.proname LIKE 'export\\_%'"
            )
        ).all()
        assert len(rows) == 6 and all(
            r.prosecdef and any(x.startswith("search_path=") for x in r.proconfig) for r in rows
        )
        for schema in ("activity", "challenge", "integration", "users"):
            for table in c.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = :s"), {"s": schema}
            ).scalars():
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    assert not c.execute(
                        text(
                            f"SELECT has_table_privilege('svc_analytics_operator', '{schema}.{table}', '{priv}')"
                        )
                    ).scalar_one(), (schema, table, priv)


def test_the_occurrence_payload_extension_is_present_in_real_events(migrator):
    with migrator.connect() as c:
        src = c.execute(
            text(
                "SELECT pg_get_functiondef('activity._occurrence_payload(activity.occurrences, text, text)'::regprocedure)"
            )
        ).scalar_one()
        assert "schedule_version_id" in src and "timezone" in src
        for name in ("create_habit", "add_schedule_version"):
            assert (
                "'user_id'"
                in c.execute(
                    text(
                        "SELECT pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'activity' AND p.proname = :n"
                    ),
                    {"n": name},
                ).scalar_one()
            )
