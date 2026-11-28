"""Needs the portable PostgreSQL (scripts/dev/pg.ps1 init/start). Skipped otherwise."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
EXPECTED_HEAD = {
    "user": "0002",
    "activity": "0006",
    "challenge": "0004",
    "integration": "0002",
    "recommendation": "0002",
}
SCHEMA_OF = {
    "user": "users",
    "activity": "activity",
    "challenge": "challenge",
    "integration": "integration",
    "recommendation": "recommendation",
}


@pytest.fixture
def migrator_url(monkeypatch: pytest.MonkeyPatch) -> str:
    url = os.environ.get("HL_TEST_MIGRATOR_URL")
    if not url:
        pytest.skip("HL_TEST_MIGRATOR_URL not set (start PostgreSQL via scripts/dev/pg.ps1)")
    monkeypatch.setenv("HL_MIGRATOR_DB_URL", url)
    return url


@pytest.mark.parametrize("slug", SCHEMA_OF)
def test_baseline_migration_applies_and_is_idempotent(slug: str, migrator_url: str) -> None:
    cfg = Config(str(REPO / "services" / slug / "alembic.ini"))
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")  # second run must be a no-op
    engine = create_engine(migrator_url)
    with engine.connect() as conn:
        version = conn.execute(
            text(f'SELECT version_num FROM "{SCHEMA_OF[slug]}".alembic_version')
        ).scalar_one()
    engine.dispose()
    assert version == EXPECTED_HEAD[slug]


@pytest.mark.parametrize(("slug", "own"), list(SCHEMA_OF.items()))
def test_service_role_is_confined_to_its_own_schema(slug: str, own: str) -> None:
    url = os.environ.get(f"HL_TEST_DB_URL_{slug.upper()}")
    if not url:
        pytest.skip("service DB URL not set")
    engine = create_engine(url)
    with engine.connect() as conn:
        for schema in SCHEMA_OF.values():
            has_usage = conn.execute(
                text("SELECT has_schema_privilege(current_user, :s, 'USAGE')"), {"s": schema}
            ).scalar_one()
            assert has_usage == (schema == own), f"{slug} role USAGE on {schema}"
        assert not conn.execute(
            text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
        ).scalar_one()
        other = next(s for s in SCHEMA_OF.values() if s != own)
        with pytest.raises(ProgrammingError):
            conn.execute(text(f'SELECT 1 FROM "{other}".alembic_version'))
    engine.dispose()
