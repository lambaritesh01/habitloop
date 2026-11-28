"""Optional RDS IAM database authentication (cloud mode only; never used locally).

Enabled with ``HL_DB_IAM_AUTH=1`` (plus ``AWS_REGION`` or ``AWS_DEFAULT_REGION``).
The connection URL then carries NO password: a short-lived token (15 minutes) is
signed with the task role's credentials for every NEW physical connection.
Signing is local (SigV4): no network call and no Secrets Manager endpoint.
The database role must be granted ``rds_iam`` and the task role ``rds-db:connect``
for exactly that role. TLS is mandatory.

STATUS: unit-tested with a fake client only; never executed against AWS.
"""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine


def iam_auth_enabled(env: dict[str, str] | None = None) -> bool:
    return (env if env is not None else os.environ).get("HL_DB_IAM_AUTH", "") == "1"


def attach_iam_auth(engine: Engine, *, region: str, client: Any | None = None) -> None:
    """Give every new connection a freshly signed IAM token as password and require TLS."""
    rds = client
    if rds is None:  # pragma: no cover - needs real AWS credentials
        import boto3

        rds = boto3.client("rds", region_name=region)

    @event.listens_for(engine, "do_connect")
    def _provide_token(dialect: Any, conn_rec: Any, cargs: Any, cparams: dict[str, Any]) -> None:
        cparams["password"] = rds.generate_db_auth_token(
            DBHostname=cparams["host"],
            Port=int(cparams.get("port", 5432)),
            DBUsername=cparams["user"],
            Region=region,
        )
        cparams["sslmode"] = "require"
