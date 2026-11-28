"""Operator tooling for failed integration events (not reachable over HTTP or by ordinary users).

``python -m hl_integration.ops status`` shows the processing counters; ``replay --id
<raw_event_id>`` re-queues one RETRY/DEAD raw event as a new outbox record. Replaying is safe: the
handler is idempotent and the Activity log key is derived from the raw event id, so an event whose
Activity write already committed is only re-confirmed. Uses ``HL_INTEGRATION_WORKER_DB_URL`` (the
worker role is the only role allowed to call ``worker_replay``).
"""

from __future__ import annotations

import argparse
import os
import uuid

from habitloop_common.clock import SystemClock
from habitloop_common.database import Database
from sqlalchemy import text


def main() -> int:
    parser = argparse.ArgumentParser(description="Integration operator tooling")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    replay = sub.add_parser("replay")
    replay.add_argument("--id", required=True, type=uuid.UUID)
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard

    enforce_local_aws_guard()
    url = os.environ.get("HL_INTEGRATION_WORKER_DB_URL")
    if not url:
        print("HL_INTEGRATION_WORKER_DB_URL is not set")
        return 2
    db = Database(url, "integration.raw_events")
    try:
        with db.system() as conn:
            if args.cmd == "status":
                r = conn.execute(text("SELECT * FROM integration.worker_status()")).one()
                print(f"received={r[0]} processed={r[1]} rejected={r[2]} retry={r[3]} dead={r[4]}")
            else:
                ok = conn.execute(
                    text("SELECT integration.worker_replay(:i, :now)"),
                    {"i": args.id, "now": SystemClock().now()},
                ).scalar_one()
                print("re-queued" if ok else "nothing to replay (not RETRY/DEAD)")
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
