"""Recommendation Service settings (HL_ environment variables).

Token verification needs only the PUBLIC key. ``HL_ACTIVITY_URL`` and ``HL_ANALYTICS_URL`` are
the explicit endpoints of the two services called on the caller's behalf; when unset,
generation and acceptance fail closed (503). Retrieval and dismissal need only the database.
"""

from __future__ import annotations

from habitloop_common.config import ServiceSettings


class RecommendationSettings(ServiceSettings):
    activity_url: str | None = None
    analytics_url: str | None = None
    ttl_days: int = 14  # an ACTIVE proposal expires after this many days
    cooldown_days: int = 14  # an unchanged dismissed proposal is not offered again for this long
