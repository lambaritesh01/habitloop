"""Generate the local partner-signing MASTER key OUTSIDE the repository.

Writes ``partner-master.key`` into ``%LOCALAPPDATA%/NAGP-AWS/habitloop/secrets``. The Integration
Service derives every connection's signing secret from it (nothing per-connection is stored). Never
prints the key; refuses to overwrite an existing key unless ``--force`` is given (overwriting
invalidates every issued connection secret).
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path


def key_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise SystemExit("LOCALAPPDATA is not set; cannot choose a directory outside the repo")
    return Path(base) / "NAGP-AWS" / "habitloop" / "secrets" / "partner-master.key"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="replace the existing key")
    args = parser.parse_args()
    path = key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not args.force:
        print(f"partner master key already exists: {path}")
        return 0
    path.write_text(secrets.token_urlsafe(48), encoding="ascii")
    print(f"generated partner master key: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
