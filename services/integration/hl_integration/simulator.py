"""HabitLoop Connect wearable SIMULATOR: a synthetic partner that calls the REAL ingestion endpoint.

Purpose: exercise partner authentication and the asynchronous pipeline without a real wearable,
provider account, subscription or OAuth registration. It uses synthetic data only and talks HTTP to
the Integration Service; it never touches a database. The connection's key id and signing secret
come from the connect response (pass them with ``--key-id`` / ``HL_SIM_KEY_ID`` and
``HL_SIM_SECRET``; the secret is never printed).

Scenarios (``python -m hl_integration.simulator <scenario> ...``)
  valid         one workout that meets the habit target
  insufficient  a smaller quantity (partial progress, no completion)
  duplicate     the SAME event sent twice (second answer is 200 duplicate)
  delayed       an event whose occurred_at is hours/days in the past (transport timestamp stays
  fresh)
  invalid       an authenticated event with an invalid business payload (stored, then rejected by
  the Lambda) bad-signature a request signed with a wrong secret (401)
  tampered      a correctly signed request whose body is altered afterwards (401)
  stale         a correctly signed request with an old transport timestamp (401)
  unknown-key   a well-formed request for a connection id that does not exist (401)

Limitations: one metric (``activity.recorded`` with a quantity and unit), no device identity, no
batching, no real clock drift or network faults, and the signing secret is supplied by the operator
rather than provisioned by OAuth.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from .security import sign

PATH = "/api/integration/v1/partners/habitloop-connect/events"


class Simulator:
    def __init__(
        self,
        base_url: str,
        key_id: str,
        secret: str,
        *,
        client: httpx.Client | None = None,
        now: Any = time.time,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._key_id = key_id
        self._secret = secret
        self._client = client or httpx.Client(timeout=5.0)
        self._now = now

    def event(
        self,
        value: float,
        unit: str,
        *,
        occurred_at: datetime | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        when = occurred_at or datetime.now(UTC)
        return {
            "event_id": event_id or f"sim-{uuid.uuid4().hex[:16]}",
            "event_type": "activity.recorded",
            "value": value,
            "unit": unit,
            "occurred_at": when.isoformat(),
        }

    def send(
        self,
        payload: dict[str, Any],
        *,
        secret: str | None = None,
        key_id: str | None = None,
        timestamp: int | None = None,
        tamper: bool = False,
    ) -> httpx.Response:
        body = json.dumps(payload, separators=(",", ":")).encode()
        ts = int(self._now()) if timestamp is None else timestamp
        signature = sign(secret or self._secret, ts, body)
        if tamper:
            body = body.replace(b'"value":', b'"value":9')  # altered AFTER signing
        return self._client.post(
            self._base + PATH,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-HL-Key-Id": key_id or self._key_id,
                "X-HL-Timestamp": str(ts),
                "X-HL-Signature": signature,
            },
        )

    # ---- scenarios
    # --------------------------------------------------------------------------------
    def run(
        self, scenario: str, *, value: float, target: float, unit: str
    ) -> list[tuple[str, int, Any]]:
        out: list[tuple[str, int, Any]] = []

        def record(label: str, r: httpx.Response) -> None:
            out.append((label, r.status_code, r.json() if r.content else None))

        if scenario == "valid":
            record("valid", self.send(self.event(target, unit)))
        elif scenario == "insufficient":
            record("insufficient", self.send(self.event(max(target / 4, 0.001), unit)))
        elif scenario == "duplicate":
            e = self.event(target, unit)
            record("first", self.send(e))
            record("second", self.send(e))
        elif scenario == "delayed":
            record(
                "delayed",
                self.send(
                    self.event(target, unit, occurred_at=datetime.now(UTC) - timedelta(hours=26))
                ),
            )
        elif scenario == "invalid":
            record("invalid", self.send(self.event(-5, unit)))
        elif scenario == "bad-signature":
            record("bad-signature", self.send(self.event(value, unit), secret="hlc_" + "x" * 43))
        elif scenario == "tampered":
            record("tampered", self.send(self.event(value, unit), tamper=True))
        elif scenario == "stale":
            record("stale", self.send(self.event(value, unit), timestamp=int(self._now()) - 3600))
        elif scenario == "unknown-key":
            record("unknown-key", self.send(self.event(value, unit), key_id=str(uuid.uuid4())))
        else:
            raise SystemExit(f"unknown scenario {scenario!r}")
        return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HabitLoop Connect wearable simulator (synthetic data only)"
    )
    parser.add_argument("scenario")
    parser.add_argument("--url", default="http://127.0.0.1:8004")
    parser.add_argument("--key-id", default=os.environ.get("HL_SIM_KEY_ID"))
    parser.add_argument(
        "--value", type=float, default=30.0, help="quantity for the generic scenarios"
    )
    parser.add_argument(
        "--target", type=float, default=30.0, help="the mapped habit's target quantity"
    )
    parser.add_argument("--unit", default="minutes")
    args = parser.parse_args()
    secret = os.environ.get("HL_SIM_SECRET")
    if not args.key_id or not secret:
        print("HL_SIM_KEY_ID (or --key-id) and HL_SIM_SECRET are required", file=sys.stderr)
        return 2
    sim = Simulator(args.url, args.key_id, secret)
    for label, status, body in sim.run(
        args.scenario, value=args.value, target=args.target, unit=args.unit
    ):
        print(f"{label}: HTTP {status} {json.dumps(body)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
