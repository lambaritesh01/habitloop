"""Signature verification is total: any header value yields True/False, never an exception (Phase 5 hardening)."""

from __future__ import annotations

import pytest
from hl_integration.security import sign, verify

SECRET = "hlc_" + "x" * 43
BODY = b'{"event_id":"e1"}'


def test_a_correct_signature_verifies() -> None:
    assert verify(SECRET, 1_700_000_000, BODY, sign(SECRET, 1_700_000_000, BODY))


@pytest.mark.parametrize(
    "header",
    ["", "v1=", "v1=zz", "v1=\u00e9\u00e9", "\u2603" * 20, "v1=" + "0" * 64, "\x00\x01", "v2=abc"],
)
def test_malformed_or_non_ascii_headers_are_rejected_not_raised(header: str) -> None:
    assert verify(SECRET, 1_700_000_000, BODY, header) is False


def test_a_signature_for_another_timestamp_or_body_is_rejected() -> None:
    good = sign(SECRET, 1_700_000_000, BODY)
    assert not verify(SECRET, 1_700_000_001, BODY, good)
    assert not verify(SECRET, 1_700_000_000, BODY + b" ", good)
