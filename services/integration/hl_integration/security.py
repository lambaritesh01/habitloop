"""Partner request authentication: per-connection HMAC-SHA256 (scheme ``hmac-sha256-v1``).

* A connection's signing secret is DERIVED:
  ``HMAC(master_key, "hl-connect-v1|<connection_id>|<key_version>")``.
  Nothing secret is stored per connection and revoking
  the connection (or bumping ``key_version``) invalidates it. The secret (``hlc_...``) is returned
  exactly once, when the connection is created.
* The signature covers the transport timestamp and the EXACT request body bytes:
  ``HMAC(secret, b"v1:" + timestamp + b"." + body)``, sent as ``X-HL-Signature: v1=<hex>`` together
  with ``X-HL-Key-Id: <connection id>`` and ``X-HL-Timestamp: <unix seconds>``. Any change to the
  body invalidates it.
* The TRANSPORT timestamp only proves the request is fresh (default +-300 s). It is unrelated to the
  activity's own ``occurred_at`` inside the body, which may legitimately be hours old (delayed
  delivery).
* Replay protection: replaying a request inside the freshness window is harmless because ingestion
  is idempotent on (connection, external event id); outside the window the request is rejected.
* Comparison is constant-time. Failures never reveal whether a key id exists.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid

SCHEME = "v1"


def derive_secret(master_key: bytes, connection_id: uuid.UUID, key_version: int) -> str:
    digest = hmac.new(
        master_key, f"hl-connect-v1|{connection_id}|{key_version}".encode(), hashlib.sha256
    ).digest()
    return "hlc_" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode("ascii"), f"{SCHEME}:{timestamp}.".encode() + body, hashlib.sha256)
    return f"{SCHEME}={mac.hexdigest()}"


def verify(secret: str, timestamp: int, body: bytes, header: str) -> bool:
    # Compare bytes: compare_digest(str, str) raises TypeError on non-ASCII input, which would
    # turn a malformed header into a 500 instead of a 401.
    expected = sign(secret, timestamp, body).encode()
    return hmac.compare_digest(expected, header.encode("utf-8", "replace"))
