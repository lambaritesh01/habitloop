# ruff: noqa: E501
"""One-shot RDS bootstrap (cloud mode): turn infra/db/bootstrap.sql into its IAM-authentication variant and run it.

The local bootstrap sets a stored password for every role (`ALTER ROLE ... PASSWORD :'..._pw'`). On RDS the application
roles must have NO password: each is granted `rds_iam` and connects with a signed IAM token (HL_DB_IAM_AUTH=1). psql
meta-commands cannot be executed through a driver and are dropped. The master user (RDS-managed secret in Secrets
Manager) is used for this step only and is made a member of `migrator` so it may create schemas owned by it.

STATUS: the transformation is unit-tested (tests/test_rds_bootstrap.py); execution against RDS has never happened.
Idempotent: safe to run again.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROLE_PASSWORD = re.compile(r"^ALTER ROLE\s+(\w+)\s+PASSWORD\s+:'\w+';\s*$", re.IGNORECASE)
APP_ROLES = (
    "migrator",
    "svc_user",
    "svc_activity",
    "svc_challenge",
    "svc_integration",
    "svc_recommendation",
    "svc_relay",
    "svc_scheduler",
    "svc_challenge_worker",
    "svc_integration_worker",
    "svc_analytics_operator",
)


def to_iam_variant(sql: str) -> str:
    """Replace every password assignment by `GRANT rds_iam`, drop psql meta-commands, keep everything else."""
    out: list[str] = []
    granted: list[str] = []
    for line in sql.splitlines():
        if line.lstrip().startswith("\\"):
            continue  # \set ON_ERROR_STOP etc.: the driver already stops at the first error
        m = ROLE_PASSWORD.match(line)
        if m:
            granted.append(m.group(1))
            out.append(f"GRANT rds_iam TO {m.group(1)};")
            if m.group(1) == "migrator":
                # The master user must be allowed to create schemas owned by `migrator` and to alter its default
                # privileges. The role exists only after the creation block above, so the grant comes here. INHERIT FALSE is
                # essential: with inheritance the master user would become a (transitive) member of `rds_iam` and could
                # no longer log in with its password (found by the first real RDS run).
                out.append("GRANT migrator TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;")
            continue
        out.append(line)
    if sorted(granted) != sorted(APP_ROLES):
        raise ValueError(f"unexpected role set in bootstrap.sql: {sorted(granted)}")
    if ":'" in "\n".join(out):
        raise ValueError("a psql variable is still referenced after the transformation")
    return "\n".join(out) + "\n"


def main() -> int:  # pragma: no cover - needs a real RDS instance
    import boto3
    import psycopg

    secret_arn = os.environ["HL_RDS_MASTER_SECRET_ARN"]
    host = os.environ["HL_RDS_HOST"]
    region = os.environ.get("AWS_REGION", "us-east-1")
    secret = json.loads(
        boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=secret_arn)[
            "SecretString"
        ]
    )
    root = Path(os.environ.get("HL_BOOTSTRAP_SQL", "/app/infra/db/bootstrap.sql"))
    sql = to_iam_variant(root.read_text(encoding="utf-8"))

    def connect(password: str, ssl: str = "require") -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(
            host=host,
            port=5432,
            dbname="habitloop",
            user=secret["username"],
            password=password,
            sslmode=ssl,
            connect_timeout=30,
            autocommit=True,
        )

    try:
        conn = connect(secret["password"])
    except psycopg.OperationalError as exc:
        if "PAM authentication failed" not in str(exc):
            raise
        # An earlier run made the master user an `rds_iam` member: from then on it can only log in with an IAM token.
        token = boto3.client("rds", region_name=region).generate_db_auth_token(
            DBHostname=host, Port=5432, DBUsername=secret["username"], Region=region
        )
        conn = connect(token)
    with conn:
        conn.execute(sql)  # type: ignore[arg-type,unused-ignore]
    print("rds bootstrap complete (roles use IAM authentication; no application password exists)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
