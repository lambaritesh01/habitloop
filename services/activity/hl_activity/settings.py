"""Activity Service settings (HL_ environment variables).

Token verification needs only the PUBLIC key (``HL_JWT_PUBLIC_KEY_FILE`` / ``_PEM``); the Activity
Service never holds signing material.
"""

from __future__ import annotations

from habitloop_common.config import ServiceSettings


class ActivitySettings(ServiceSettings):
    pass
