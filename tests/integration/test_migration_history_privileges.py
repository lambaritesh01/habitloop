"""Least privilege on Alembic's bookkeeping tables (Phase 4 preflight).

Runtime API roles and background-job roles must not be able to read or alter migration history:
only the ``migrator`` owner may. Needs the local PostgreSQL (``test.ps1 -Integration``).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
SCHEMA_OF = {
    "user": "users",
    "activity": "activity",
    "challenge": "challenge",
    "integration": "integration",
    "recommendation": "recommendation",
}
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


@pytest.fixture
def superuser_engine() -> Iterator[Engine]:
    url = os.environ.get("HL_TEST_SUPERUSER_URL")
    if not url:
        pytest.skip("HL_TEST_SUPERUSER_URL not set (start PostgreSQL via scripts/dev/pg.ps1)")
    engine = create_engine(url.rsplit("/", 1)[0] + "/habitloop")
    yield engine
    engine.dispose()


def _migrate_all(monkeypatch: pytest.MonkeyPatch) -> None:
    url = os.environ.get("HL_TEST_MIGRATOR_URL")
    if not url:
        pytest.skip("HL_TEST_MIGRATOR_URL not set")
    monkeypatch.setenv("HL_MIGRATOR_DB_URL", url)
    for slug in SCHEMA_OF:
        command.upgrade(Config(str(REPO / "services" / slug / "alembic.ini")), "head")


def test_no_runtime_or_public_privilege_on_any_version_table(
    superuser_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _migrate_all(monkeypatch)
    offenders: list[str] = []
    with superuser_engine.connect() as conn:
        roles = [
            r[0]
            for r in conn.execute(
                text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'svc\\_%' ORDER BY 1")
            )
        ]
        assert len(roles) >= 6
        for schema in SCHEMA_OF.values():
            table = f"{schema}.alembic_version"
            owner = conn.execute(
                text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass(:t)"),
                {"t": table},
            ).scalar_one()
            assert owner == "migrator"
            for priv in PRIVILEGES:
                for role in [*roles, "public"]:
                    if conn.execute(
                        text("SELECT has_table_privilege(:r, :t, :p)"),
                        {"r": role, "t": table, "p": priv},
                    ).scalar_one():
                        offenders.append(f"{role} has {priv} on {table}")
    assert offenders == []


@pytest.mark.parametrize(("slug", "schema"), list(SCHEMA_OF.items()))
def test_runtime_role_cannot_read_or_rewrite_its_own_migration_history(
    slug: str, schema: str
) -> None:
    url = os.environ.get(f"HL_TEST_DB_URL_{slug.upper()}")
    if not url:
        pytest.skip("service DB URL not set")
    engine = create_engine(url)
    with engine.connect() as conn:
        for sql in (
            f'SELECT version_num FROM "{schema}".alembic_version',
            f"UPDATE \"{schema}\".alembic_version SET version_num = 'tampered'",
            f'DELETE FROM "{schema}".alembic_version',
        ):
            with pytest.raises(ProgrammingError):
                conn.execute(text(sql))
            conn.rollback()
    engine.dispose()


def test_migrator_can_still_run_and_rerun_migrations(monkeypatch: pytest.MonkeyPatch) -> None:
    _migrate_all(monkeypatch)
    _migrate_all(monkeypatch)  # idempotent re-run with the revoke in place
