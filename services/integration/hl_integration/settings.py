"""Integration Service settings (HL_ environment variables).

* ``HL_PARTNER_MASTER_KEY_FILE`` (or ``HL_PARTNER_MASTER_KEY`` injected from a secret store): the
  server-side key from which each connection's signing secret is DERIVED. No per-connection secret
  is stored in the database; the secret is shown once when the connection is created. Without a
  master key, connecting and ingestion fail closed (503).
* ``HL_ACTIVITY_URL``: the explicit local Activity endpoint used to verify habit ownership on the
  caller's behalf.
* ``HL_INTEGRATION_WORKER_DB_URL``: the normalisation worker's own database role (never used by the
  API).
"""

from __future__ import annotations

from pathlib import Path

from habitloop_common.config import ServiceSettings
from pydantic import SecretStr


class IntegrationSettings(ServiceSettings):
    activity_url: str | None = None
    integration_worker_db_url: str | None = None
    partner_master_key: SecretStr | None = None
    partner_master_key_file: str | None = None
    max_body_bytes: int = 8192
    signature_skew_seconds: int = 300
    max_processing_attempts: int = 5

    def master_key(self) -> bytes | None:
        """The master key bytes, or None when not configured (callers fail closed)."""
        if self.partner_master_key is not None:
            raw = self.partner_master_key.get_secret_value().strip()
        elif self.partner_master_key_file:
            try:
                raw = Path(self.partner_master_key_file).read_text(encoding="utf-8").strip()
            except OSError:
                return None
        else:
            return None
        return raw.encode("utf-8") if len(raw) >= 32 else None
