"""Generate a local ES256 (P-256) signing key pair OUTSIDE the repository.

Writes ``jwt-private.pem`` / ``jwt-public.pem`` into ``%LOCALAPPDATA%/NAGP-AWS/habitloop/secrets``.
Never prints key material; refuses to overwrite existing keys unless ``--force`` is given
(overwriting invalidates every token already issued).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def secrets_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise SystemExit("LOCALAPPDATA is not set; cannot choose a key directory outside the repo")
    return Path(base) / "NAGP-AWS" / "habitloop" / "secrets"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="replace existing keys")
    args = parser.parse_args()
    target = secrets_dir()
    target.mkdir(parents=True, exist_ok=True)
    private_path, public_path = target / "jwt-private.pem", target / "jwt-public.pem"
    if private_path.exists() and public_path.exists() and not args.force:
        print(f"keys already exist: {private_path}")
        return 0
    key = ec.generate_private_key(ec.SECP256R1())
    private_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    print(f"generated ES256 key pair in {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
