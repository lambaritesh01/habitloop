"""The RDS bootstrap transformation (cloud mode). Pure text processing: no database, no AWS."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "rds_bootstrap", REPO / "scripts" / "deploy" / "rds_bootstrap.py"
)
assert _spec and _spec.loader
rds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rds)

SQL = (REPO / "infra" / "db" / "bootstrap.sql").read_text(encoding="utf-8")


def test_every_password_assignment_becomes_an_rds_iam_grant() -> None:
    out = rds.to_iam_variant(SQL)
    assert "PASSWORD" not in out.upper().replace("NO PASSWORD", "")
    for role in rds.APP_ROLES:
        assert f"GRANT rds_iam TO {role};" in out
    assert out.count("GRANT rds_iam TO") == 11


def test_no_psql_meta_commands_or_variables_remain_and_everything_else_is_kept() -> None:
    out = rds.to_iam_variant(SQL)
    assert not any(line.lstrip().startswith("\\") for line in out.splitlines())
    assert ":'" not in out
    assert "REVOKE ALL ON SCHEMA public FROM PUBLIC;" in out
    assert "CREATE SCHEMA IF NOT EXISTS" in out
    # the grant must come AFTER the roles are created (a real RDS run failed when it came first)
    assert out.index("CREATE ROLE") < out.index("GRANT migrator TO CURRENT_USER WITH INHERIT FALSE")
    assert out.index("GRANT migrator TO CURRENT_USER WITH INHERIT FALSE") < out.index(
        "CREATE SCHEMA IF NOT EXISTS"
    )


def test_an_unexpected_role_set_is_refused() -> None:
    with pytest.raises(ValueError):
        rds.to_iam_variant(
            SQL.replace("ALTER ROLE svc_relay           PASSWORD :'svc_relay_pw';", "")
        )
