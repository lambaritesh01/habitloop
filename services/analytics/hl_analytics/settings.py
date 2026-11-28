"""Analytics Service settings (HL_ variables); every AWS endpoint must be a local emulator.

``HL_DYNAMODB_ENDPOINT`` (base setting), ``HL_DYNAMODB_TABLE`` (default ``habitloop-analytics``),
``HL_SQS_ENDPOINT`` and ``HL_ANALYTICS_QUEUE_URL`` for the consumer,
``HL_ANALYTICS_OPERATOR_DB_URL`` for the rebuild CLI only (never used by the API).
"""

from __future__ import annotations

from habitloop_common.config import ServiceSettings


class AnalyticsSettings(ServiceSettings):
    sqs_endpoint: str | None = None
    analytics_queue_url: str | None = None
    analytics_dlq_url: str | None = None
    analytics_operator_db_url: str | None = None
    min_cohort_size: int = 3
    max_receive_count: int = 5
