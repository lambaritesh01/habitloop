"""Challenge Service settings (HL_ environment variables).

Token verification needs only the PUBLIC key. ``HL_ACTIVITY_URL`` and ``HL_USER_URL`` are the
explicit local endpoints of the two services the API calls on the caller's behalf; when unset,
joining fails closed (503). The worker has its own database role (``HL_WORKER_DB_URL``) and never
serves HTTP.
"""

from __future__ import annotations

from habitloop_common.config import ServiceSettings


class ChallengeSettings(ServiceSettings):
    activity_url: str | None = None
    user_url: str | None = None
    worker_db_url: str | None = None
    max_delivery_attempts: int = 5
