"""Bootstrap + migrations against a brand-new, empty database (then dropped).

Proves the foundation does not depend on state left over in the long-lived local database.
Needs the superuser URL, the psql binary and the generated role passwords (scripts/dev/test.ps1).
"""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration
REPO = Path(__file__).resolve().parents[2]
ROLE_VARS = {
    "migrator_pw": "HL_PW_MIGRATOR",
    "svc_user_pw": "HL_PW_SVC_USER",
    "svc_activity_pw": "HL_PW_SVC_ACTIVITY",
    "svc_challenge_pw": "HL_PW_SVC_CHALLENGE",
    "svc_integration_pw": "HL_PW_SVC_INTEGRATION",
    "svc_recommendation_pw": "HL_PW_SVC_RECOMMENDATION",
    "svc_relay_pw": "HL_PW_SVC_RELAY",
    "svc_scheduler_pw": "HL_PW_SVC_SCHEDULER",
    "svc_challenge_worker_pw": "HL_PW_SVC_CHALLENGE_WORKER",
    "svc_integration_worker_pw": "HL_PW_SVC_INTEGRATION_WORKER",
    "svc_analytics_operator_pw": "HL_PW_SVC_ANALYTICS_OPERATOR",
}
SERVICES_WITH_SCHEMA = ("user", "activity", "challenge", "integration", "recommendation")


def _with_db(url: str, name: str) -> str:
    return url.rsplit("/", 1)[0] + "/" + name


@pytest.fixture
def clean_db() -> Iterator[tuple[str, str, dict[str, str]]]:
    try:
        superuser = os.environ["HL_TEST_SUPERUSER_URL"]
        psql = os.environ["HL_TEST_PSQL"]
        env_file = os.environ["HL_TEST_LOCAL_ENV_FILE"]
    except KeyError:
        pytest.skip("clean-database inputs not provided (run scripts/dev/test.ps1 -Integration)")
    passwords = dict(
        line.split("=", 1) for line in Path(env_file).read_text().splitlines() if "=" in line
    )
    name = "habitloop_clean_" + uuid.uuid4().hex[:8]
    admin = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield name, psql, passwords
    finally:
        with admin.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :n"),
                {"n": name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()


def _run_bootstrap(
    psql: str, name: str, passwords: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    host_port = os.environ["HL_TEST_MIGRATOR_URL"].split("@", 1)[1].split("/", 1)[0]
    host, port = host_port.split(":")
    args = [psql, "-h", host, "-p", port, "-U", "postgres", "-d", name, "-v", "ON_ERROR_STOP=1"]
    for var, key in ROLE_VARS.items():
        args += ["-v", f"{var}={passwords[key]}"]
    args += ["-f", str(REPO / "infra" / "db" / "bootstrap.sql")]
    env = {**os.environ, "PGPASSWORD": passwords["HL_PG_SUPERUSER_PASSWORD"]}
    return subprocess.run(args, env=env, capture_output=True, text=True, check=False)


def test_bootstrap_and_all_migrations_work_on_an_empty_database(
    clean_db: tuple[str, str, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    name, psql, passwords = clean_db
    for _ in range(2):  # bootstrap must be idempotent
        done = _run_bootstrap(psql, name, passwords)
        assert done.returncode == 0, done.stderr
    migrator_url = _with_db(os.environ["HL_TEST_MIGRATOR_URL"], name)
    runtime_url = _with_db(os.environ["HL_TEST_DB_URL_USER"], name)
    monkeypatch.setenv("HL_MIGRATOR_DB_URL", migrator_url)
    for slug in SERVICES_WITH_SCHEMA:
        command.upgrade(Config(str(REPO / "services" / slug / "alembic.ini")), "head")

    migrator = create_engine(migrator_url)
    runtime = create_engine(runtime_url)
    try:
        with migrator.connect() as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'users'")
                )
            }
            assert tables == {"tenants", "users", "tenant_invitations", "alembic_version"}
            policies = conn.execute(
                text("SELECT count(*) FROM pg_policies WHERE schemaname = 'users'")
            ).scalar_one()
            assert policies == 7  # 3 migrator + 4 runtime
            versions = {
                s: conn.execute(text(f'SELECT version_num FROM "{s}".alembic_version')).scalar_one()
                for s in ("users", "activity", "challenge", "integration", "recommendation")
            }
        assert versions == {
            "users": "0002",
            "activity": "0006",
            "challenge": "0004",
            "integration": "0002",
            "recommendation": "0002",
        }

        # behaviour on the fresh database: bootstrap function works, RLS isolates, defaults are least-privilege
        with runtime.begin() as conn:
            tenant_a, user_a = conn.execute(
                text(
                    "SELECT out_tenant_id, out_user_id FROM users.register_new_tenant("
                    "'Clean Co', 'clean-co-aaaaaa', 'clean@example.test', 'Cleaner', '$argon2id$x', 'UTC')"
                )
            ).one()
        with runtime.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM users.users")).scalar_one() == 0
        with runtime.begin() as conn:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_a)})
            assert conn.execute(text("SELECT id FROM users.users")).scalar_one() == user_a
        with runtime.connect() as conn:
            assert not conn.execute(
                text("SELECT has_table_privilege(current_user, 'users.users', 'UPDATE')")
            ).scalar_one()

        # Activity: tables, policies, RLS and the schedule functions work on a fresh database
        activity_runtime = create_engine(_with_db(os.environ["HL_TEST_DB_URL_ACTIVITY"], name))
        try:
            with migrator.connect() as conn:
                a_tables = {
                    r[0]
                    for r in conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'activity'")
                    )
                }
                assert a_tables == {
                    "habits",
                    "habit_schedule_versions",
                    "occurrences",
                    "activity_logs",
                    "outbox",
                    "alembic_version",
                }
                a_policies = conn.execute(
                    text("SELECT count(*) FROM pg_policies WHERE schemaname = 'activity'")
                ).scalar_one()
                assert a_policies == 9  # 5 migrator + 4 runtime (the outbox has no runtime policy)
            with activity_runtime.begin() as conn:
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true),"
                        " set_config('app.role', 'MEMBER', true)"
                    ),
                    {"t": str(tenant_a), "u": str(user_a)},
                )
                habit_id = conn.execute(
                    text(
                        "SELECT out_habit_id FROM activity.create_habit('Clean', NULL, 'x', 1, NULL, 'DAILY',"
                        " ARRAY[1,2,3,4,5,6,7]::smallint[], '07:00', '21:00', 'UTC', DATE '2026-12-05',"
                        " TIMESTAMPTZ '2026-12-05 00:00+00', '[]'::jsonb, 'clean', now())"
                    )
                ).scalar_one()
            with activity_runtime.begin() as conn:
                assert conn.execute(text("SELECT count(*) FROM activity.habits")).scalar_one() == 0
            with activity_runtime.begin() as conn:
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"
                    ),
                    {"t": str(tenant_a), "u": str(user_a)},
                )
                assert conn.execute(text("SELECT id FROM activity.habits")).scalar_one() == habit_id
            with activity_runtime.connect() as conn:
                assert not conn.execute(
                    text("SELECT has_table_privilege(current_user, 'activity.habits', 'UPDATE')")
                ).scalar_one()
                assert not conn.execute(
                    text("SELECT has_table_privilege(current_user, 'activity.outbox', 'SELECT')")
                ).scalar_one()
        finally:
            activity_runtime.dispose()

        # Challenge: tables, policies and the narrow function surface on a fresh database
        with migrator.connect() as conn:
            c_tables = {
                r[0]
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'challenge'")
                )
            }
            assert c_tables == {
                "communities",
                "community_members",
                "challenges",
                "invitations",
                "participations",
                "progress_ledger",
                "processed_events",
                "inbox",
                "source_watermarks",
                "outbox",
                "alembic_version",
            }
            assert (
                conn.execute(
                    text("SELECT count(*) FROM pg_policies WHERE schemaname = 'challenge'")
                ).scalar_one()
                == 15
            )
            for role, expected in (
                ("svc_challenge", 16),
                ("svc_relay", 7),
                ("svc_challenge_worker", 6),
            ):
                n = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                        "WHERE n.nspname = 'challenge' AND has_function_privilege(:r, p.oid, 'EXECUTE')"
                    ),
                    {"r": role},
                ).scalar_one()
                assert n == expected, (role, n)
        challenge_runtime = create_engine(_with_db(os.environ["HL_TEST_DB_URL_CHALLENGE"], name))
        try:
            with challenge_runtime.begin() as conn:
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"
                    ),
                    {"t": str(tenant_a), "u": str(user_a)},
                )
                created = conn.execute(
                    text(
                        "SELECT challenge.create_challenge('Clean challenge', NULL, 'PUBLIC', 3, DATE '2026-12-05', "
                        "DATE '2026-12-09', NULL, TIMESTAMPTZ '2026-12-05 10:00+00')"
                    )
                ).scalar_one()
            # no context: the function fails closed instead of returning rows
            with (
                pytest.raises(Exception, match="context required"),
                challenge_runtime.begin() as conn,
            ):
                conn.execute(
                    text(
                        "SELECT count(*) FROM challenge.list_challenges('public', NULL, NULL, 10, now())"
                    )
                )
            with challenge_runtime.begin() as conn:
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"
                    ),
                    {"t": str(tenant_a), "u": str(user_a)},
                )
                rows = conn.execute(
                    text(
                        "SELECT out_id FROM challenge.list_challenges('mine', NULL, NULL, 10, TIMESTAMPTZ '2026-12-05 10:00+00')"
                    )
                ).all()
                assert [r[0] for r in rows] == [created]
            # the intended authorization behaviour, not only "no context fails": ANOTHER tenant's and ANOTHER
            # user's context see nothing of this creator's challenges, and a garbage context fails closed
            for tenant, user in ((uuid.uuid4(), uuid.uuid4()), (tenant_a, uuid.uuid4())):
                with challenge_runtime.begin() as conn:
                    conn.execute(
                        text(
                            "SELECT set_config('app.tenant_id', :t, true), set_config('app.user_id', :u, true)"
                        ),
                        {"t": str(tenant), "u": str(user)},
                    )
                    mine = conn.execute(
                        text(
                            "SELECT out_id FROM challenge.list_challenges('mine', NULL, NULL, 10, TIMESTAMPTZ '2026-12-05 10:00+00')"
                        )
                    ).all()
                    assert mine == []
            with pytest.raises(Exception), challenge_runtime.begin() as conn:  # noqa: B017
                conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', 'garbage', true), set_config('app.user_id', 'x', true)"
                    )
                )
                conn.execute(
                    text(
                        "SELECT count(*) FROM challenge.list_challenges('mine', NULL, NULL, 10, now())"
                    )
                )
        finally:
            challenge_runtime.dispose()

        # Integration: tables, policies and the narrow function surfaces on a fresh database
        with migrator.connect() as conn:
            i_tables = {
                r[0]
                for r in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'integration'")
                )
            }
            assert i_tables == {
                "partners",
                "connections",
                "raw_events",
                "outbox",
                "alembic_version",
            }
            assert (
                conn.execute(
                    text("SELECT count(*) FROM pg_policies WHERE schemaname = 'integration'")
                ).scalar_one()
                == 7
            )
            for role, expected in (
                ("svc_integration", 7),
                ("svc_relay", 5),
                ("svc_integration_worker", 5),
            ):
                n = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'integration' AND has_function_privilege(:r, p.oid, 'EXECUTE')"
                    ),
                    {"r": role},
                ).scalar_one()
                assert n == expected, (role, n)
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM integration.partners WHERE code = 'habitloop-connect'"
                    )
                ).scalar_one()
                == 1
            )

        # downgrade removes the user schema objects, upgrade restores them
        cfg = Config(str(REPO / "services" / "user" / "alembic.ini"))
        command.downgrade(cfg, "0001")
        with migrator.connect() as conn:
            assert conn.execute(text("SELECT to_regclass('users.users')")).scalar_one() is None
        command.upgrade(cfg, "head")
        with migrator.connect() as conn:
            assert conn.execute(text("SELECT to_regclass('users.users')")).scalar_one() is not None
    finally:
        migrator.dispose()
        runtime.dispose()
