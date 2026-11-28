"""Operator tooling for the analytics projection (not reachable over HTTP or by ordinary users).

  python -m hl_analytics.ops init     create the local table and queues (emulator only)
  python -m hl_analytics.ops refresh  recompute summaries computed for an earlier local date
  python -m hl_analytics.ops rebuild --tenant T --user U   rebuild one user from the snapshot
  python -m hl_analytics.ops rebuild --challenges          challenge/participation projections
  python -m hl_analytics.ops rebuild --all                 every scope and every challenge

``rebuild`` needs ``HL_ANALYTICS_OPERATOR_DB_URL`` (the ``svc_analytics_operator`` role: read-only
export functions, no table privileges).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from habitloop_common.clock import SystemClock
from habitloop_common.database import Database
from habitloop_common.metrics import EmfMetrics

from .aws import dynamodb_client, sqs_client
from .projector import Projector
from .rebuild import Rebuilder
from .settings import AnalyticsSettings
from .store import Store

QUEUE, DLQ = "habitloop-analytics-queue", "habitloop-analytics-dlq"


def init_queues(sqs: Any) -> tuple[str, str]:
    """Create the main queue and its dead-letter queue (local emulator). Returns their URLs."""
    dlq = sqs.create_queue(QueueName=DLQ)["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    queue = sqs.create_queue(
        QueueName=QUEUE,
        Attributes={
            "VisibilityTimeout": "30",
            "RedrivePolicy": f'{{"deadLetterTargetArn":"{arn}","maxReceiveCount":"5"}}',
        },
    )["QueueUrl"]
    return str(queue), str(dlq)


def main() -> int:
    parser = argparse.ArgumentParser(description="Analytics operator tooling")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("refresh")
    rb = sub.add_parser("rebuild")
    rb.add_argument("--tenant")
    rb.add_argument("--user")
    rb.add_argument("--challenges", action="store_true")
    rb.add_argument("--all", action="store_true")
    args = parser.parse_args()
    from habitloop_common.guard import enforce_local_aws_guard

    enforce_local_aws_guard()
    settings = AnalyticsSettings()
    store = Store(dynamodb_client(settings.dynamodb_endpoint), settings.dynamodb_table)
    if args.cmd == "init":
        store.ensure_table()
        queue, dlq = init_queues(sqs_client(settings.sqs_endpoint))
        print(f"table {settings.dynamodb_table} ready; queue {queue}; dead-letter queue {dlq}")
        return 0
    clock = SystemClock()
    projector = Projector(store, clock, EmfMetrics("analytics"))
    if args.cmd == "refresh":
        print(f"refreshed {projector.refresh_stale()} summaries")
        return 0
    url = os.environ.get("HL_ANALYTICS_OPERATOR_DB_URL")
    if not url:
        print("HL_ANALYTICS_OPERATOR_DB_URL is not set", file=sys.stderr)
        return 2
    db = Database(url, "activity.habits")
    try:
        rebuilder = Rebuilder(store, projector, db, clock)
        if args.all:
            print(rebuilder.rebuild_all())
        elif args.challenges:
            print(rebuilder.rebuild_challenges())
        elif args.tenant and args.user:
            print(rebuilder.rebuild_user(args.tenant, args.user))
        else:
            print("choose --tenant/--user, --challenges or --all", file=sys.stderr)
            return 2
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
