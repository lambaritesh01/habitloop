"""Repo-wide pytest fixtures: every test starts from a clean, local-only environment."""

from __future__ import annotations

import os

import pytest

_SCRUB_PREFIXES = ("AWS_", "HL_")


@pytest.fixture(autouse=True)
def _clean_local_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove inherited AWS/HL variables so tests can never touch real AWS (fail-closed)."""
    for name in list(os.environ):
        # HL_TEST_* carries local test-database URLs injected by scripts/dev/test.ps1.
        if name.startswith(_SCRUB_PREFIXES) and not name.startswith("HL_TEST_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HL_ENV", "local")
