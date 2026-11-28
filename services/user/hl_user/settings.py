"""User Service settings (HL_ environment variables). Secrets are SecretStr and never logged."""

from __future__ import annotations

from habitloop_common.config import ServiceSettings
from pydantic import SecretStr


class UserSettings(ServiceSettings):
    # Signing key (inline PEM, e.g. from a secret store, or a file path). User Service only.
    jwt_private_key_pem: SecretStr | None = None
    jwt_private_key_file: str | None = None
    access_token_ttl_seconds: int = 900  # 15 minutes (architecture decision)
    # Argon2id cost parameters; tune for the target CPU (tests lower them for speed).
    argon2_time_cost: int = 3
    argon2_memory_cost_kib: int = 65536
    argon2_parallelism: int = 4
