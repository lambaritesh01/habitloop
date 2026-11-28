"""RDS IAM authentication hook (cloud mode only): unit tests with a fake token client, no AWS."""

from __future__ import annotations

from typing import Any

from habitloop_common.db_iam import attach_iam_auth, iam_auth_enabled
from sqlalchemy import create_engine


class FakeRds:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_db_auth_token(self, **kw: Any) -> str:
        self.calls.append(kw)
        return "signed-token"


def test_flag_is_off_by_default_and_only_exactly_one_enables_it() -> None:
    assert iam_auth_enabled({}) is False
    assert iam_auth_enabled({"HL_DB_IAM_AUTH": "true"}) is False
    assert iam_auth_enabled({"HL_DB_IAM_AUTH": "1"}) is True


def test_every_new_connection_gets_a_fresh_token_and_tls() -> None:
    engine = create_engine("postgresql+psycopg://svc_activity@db.example.internal:5432/habitloop")
    fake = FakeRds()
    attach_iam_auth(engine, region="us-east-1", client=fake)
    cparams: dict[str, Any] = {"host": "db.example.internal", "port": 5432, "user": "svc_activity"}
    # SQLAlchemy invokes `do_connect` listeners as (dialect, conn_rec, cargs, cparams)
    engine.dialect.dispatch.do_connect(engine.dialect, None, (), cparams)
    assert cparams["password"] == "signed-token"
    assert cparams["sslmode"] == "require"
    assert fake.calls == [
        {
            "DBHostname": "db.example.internal",
            "Port": 5432,
            "DBUsername": "svc_activity",
            "Region": "us-east-1",
        }
    ]
