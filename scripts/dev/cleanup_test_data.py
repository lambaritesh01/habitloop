"""Delete SYNTHETIC tenants (and every row that belongs to them) created at or after a cutoff. Local development database only.

The native HTTP suites and the demonstration seeder create real tenants through the public APIs and, by design, leave them
behind (they are independent and repeatable). Left unchecked they accumulate and slow every outbox-draining backend test.
This tool removes them. It is DRY-RUN by default; nothing is deleted without ``--apply``.

Scope and safety:
  * only tenants whose ``users.tenants.created_at >= --since`` (required; no default), so earlier data is never touched;
  * tenant-scoped rows only (plus challenges owned by those tenants); tables without a tenant column
    (partners, processed-event ids, watermarks, alembic_version) are left alone;
  * connects as the ``migrator`` role through ``HL_MIGRATOR_DB_URL`` (set by cleanup_test_data.ps1; never printed);
  * one transaction: all or nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime

from sqlalchemy import create_engine, text

# Child tables first (foreign-key order). Each entry: (label, DELETE statement using :t = tenant id array).
STEPS: list[tuple[str, str]] = [
    ("recommendation.recommendations", "DELETE FROM recommendation.recommendations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("integration.raw_events", "DELETE FROM integration.raw_events WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("integration.connections", "DELETE FROM integration.connections WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("integration.outbox", "DELETE FROM integration.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("challenge.participations", "DELETE FROM challenge.participations WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("challenge.challenges (owned)", "DELETE FROM challenge.challenges WHERE owner_tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("challenge.communities", "DELETE FROM challenge.communities WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("challenge.inbox", "DELETE FROM challenge.inbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("challenge.outbox", "DELETE FROM challenge.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("activity.habits (+logs, occurrences, schedule versions)", "DELETE FROM activity.habits WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("activity.outbox", "DELETE FROM activity.outbox WHERE tenant_id = ANY(CAST(:t AS uuid[]))"),
    ("users.tenants (+users, invitations)", "DELETE FROM users.tenants WHERE id = ANY(CAST(:t AS uuid[]))"),
]  # fmt: skip


# Tenant ids present in tenant-scoped tables but unknown to users.tenants of THIS database.
_NO_TENANT = "NOT EXISTS (SELECT 1 FROM users.tenants t WHERE t.id = x.tenant_id)"
ORPHAN_IDS_SQL = " UNION ".join(
    f"SELECT DISTINCT x.tenant_id FROM {tbl} x WHERE {_NO_TENANT}"  # noqa: S608 - constants only
    for tbl in (
        "activity.habits",
        "activity.outbox",
        "challenge.inbox",
        "challenge.outbox",
        "challenge.participations",
        "integration.connections",
        "integration.outbox",
        "recommendation.recommendations",
    )
)


DISPOSABLE = r"habitloop_(test|native|clean)(_[a-z0-9]{1,16})?"


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--since", help="ISO-8601 timestamp with zone, e.g. 2026-11-28T04:00:00Z")
    ap.add_argument(
        "--orphans",
        action="store_true",
        help="instead of --since: select tenant ids that appear in tenant-scoped tables but have "
        "NO row in users.tenants of this database AND that do exist in --from-db (provenance: "
        "rows a misdirected writer put here for tenants that live in that disposable database)",
    )
    ap.add_argument("--from-db", help="disposable database (habitloop_native, ...) for --orphans")
    ap.add_argument("--apply", action="store_true", help="actually delete (default: dry run)")
    args = ap.parse_args()
    if bool(args.since) == bool(args.orphans):
        print("give exactly one of --since or --orphans", file=sys.stderr)
        return 2
    since = datetime.fromisoformat(args.since.replace("Z", "+00:00")) if args.since else None
    if since is not None and since.tzinfo is None:
        print("--since needs a time zone (e.g. ...Z)", file=sys.stderr)
        return 2
    url = os.environ.get("HL_MIGRATOR_DB_URL")
    if not url:
        print("HL_MIGRATOR_DB_URL is not set (run cleanup_test_data.ps1)", file=sys.stderr)
        return 2
    # Environment guards: loopback PostgreSQL only, local environment only.
    if "@127.0.0.1:" not in url or os.environ.get("HL_ENV") != "local":
        print("refusing: only the local loopback database in HL_ENV=local", file=sys.stderr)
        return 2

    engine = create_engine(url)
    with engine.begin() as conn:
        if args.orphans:
            if not args.from_db or not re.fullmatch(DISPOSABLE, args.from_db):
                print("--orphans needs --from-db <disposable database name>", file=sys.stderr)
                return 2
            other = create_engine(url.rsplit("/", 1)[0] + "/" + args.from_db)
            with other.connect() as oc:
                known = {str(r[0]) for r in oc.execute(text("SELECT id FROM users.tenants"))}
            other.dispose()
            orphan = {str(r[0]) for r in conn.execute(text(ORPHAN_IDS_SQL))}
            ids = sorted(orphan & known)
            print(
                f"orphan tenant ids here={len(orphan)}; of those living in {args.from_db}={len(ids)}"
            )
        else:
            ids = [
                str(r[0])
                for r in conn.execute(
                    text("SELECT id FROM users.tenants WHERE created_at >= :s"), {"s": since}
                )
            ]
        total = conn.execute(text("SELECT count(*) FROM users.tenants")).scalar_one()
        oldest = (
            None
            if args.orphans
            else conn.execute(
                text("SELECT min(created_at) FROM users.tenants WHERE created_at >= :s"),
                {"s": since},
            ).scalar()
        )
        print(
            f"tenants total={total}  at/after cutoff={len(ids)}  kept={total - len(ids)}  earliest selected={oldest}"
        )
        if not ids:
            print("nothing to delete")
            return 0
        literal = "{" + ",".join(ids) + "}"
        for label, sql in STEPS:
            if args.apply:
                n = conn.execute(text(sql), {"t": literal}).rowcount
                print(f"  deleted {n:>7}  {label}")
            else:
                probe = sql.replace("DELETE FROM", "SELECT count(*) FROM", 1)
                n = conn.execute(text(probe), {"t": literal}).scalar_one()
                print(f"  would delete {n:>7}  {label}")
        if not args.apply:
            print("dry run: nothing deleted (add --apply)")
            conn.rollback()
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
