"""Fail-closed guard: local runs must never pick up real AWS credentials or endpoints."""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlparse

ALLOWED_ENVS = {"local", "test", "aws"}
_FORBIDDEN_VARS = (
    "AWS_PROFILE",
    "AWS_DEFAULT_PROFILE",
    "AWS_SESSION_TOKEN",
    "AWS_SECURITY_TOKEN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
    "AWS_ROLE_ARN",
    "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
    "AWS_CONTAINER_CREDENTIALS_FULL_URI",
)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "moto", "postgres"}


class LocalSafetyError(RuntimeError):
    """Raised when a local/test process is configured in a way that could reach real AWS."""


def _host(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def cloud_mode(env: Mapping[str, str] | None = None) -> bool:
    """True only in a deliberate cloud deployment (HL_ENV=aws plus the explicit runtime opt-in)."""
    env = os.environ if env is None else env
    return env.get("HL_ENV") == "aws" and env.get("HL_ALLOW_AWS_RUNTIME") == "1"


def _check_cloud_mode(env: Mapping[str, str]) -> None:
    """Cloud mode is a deliberate, explicit opt-in and must look like a real deployment.

    It needs ``HL_ALLOW_AWS_RUNTIME=1`` (set only in the deployed task definitions, never in local
    files), and it must NOT carry the local dummy credentials or any emulator endpoint, so a
    half-local configuration cannot run in the cloud.
    """
    if env.get("HL_ALLOW_AWS_RUNTIME") != "1":
        raise LocalSafetyError(
            "HL_ENV=aws is not enabled: it needs HL_ALLOW_AWS_RUNTIME=1 "
            "(set only by an approved deployment)"
        )
    problems: list[str] = []
    if env.get("AWS_ACCESS_KEY_ID") == "local":
        problems.append("the local dummy AWS credentials are present")
    for name in ("HL_DYNAMODB_ENDPOINT", "HL_SQS_ENDPOINT"):
        if env.get(name):
            problems.append(f"{name} (an emulator endpoint) is set")
    for name, value in env.items():
        if name.startswith("AWS_ENDPOINT_URL") and value:
            problems.append(f"{name} is set")
    if problems:
        raise LocalSafetyError("Refusing to start in cloud mode: " + "; ".join(problems))


def enforce_local_aws_guard(env: Mapping[str, str] | None = None) -> None:
    """Raise :class:`LocalSafetyError` unless the environment is safe for local execution.

    Rules when ``HL_ENV`` is ``local`` or ``test`` (the default is ``local``):
    * no AWS profile / session / role variables are present;
    * ``AWS_ACCESS_KEY_ID`` is absent or the dummy value ``local``;
    * every ``AWS_ENDPOINT_URL*`` and ``HL_DYNAMODB_ENDPOINT`` points at a loopback/emulator host.
    Unknown ``HL_ENV`` values are rejected. Real-AWS mode (``aws``) is not enabled in Phase 2.
    """
    env = os.environ if env is None else env
    mode = env.get("HL_ENV", "local")
    if mode not in ALLOWED_ENVS:
        raise LocalSafetyError(f"HL_ENV={mode!r} is not one of {sorted(ALLOWED_ENVS)}")
    if mode == "aws":
        _check_cloud_mode(env)
        return

    problems: list[str] = [f"{v} is set" for v in _FORBIDDEN_VARS if env.get(v)]
    key = env.get("AWS_ACCESS_KEY_ID")
    if key not in (None, "", "local"):
        problems.append("AWS_ACCESS_KEY_ID is not the dummy value 'local'")
    for name, value in env.items():
        is_endpoint = name.startswith("AWS_ENDPOINT_URL") or name in (
            "HL_DYNAMODB_ENDPOINT",
            "HL_SQS_ENDPOINT",
        )
        if is_endpoint and value and _host(value) not in _LOCAL_HOSTS:
            problems.append(f"{name} does not point at a local emulator")
    if problems:
        raise LocalSafetyError(
            "Refusing to start: local mode must not see real AWS configuration ("
            + "; ".join(problems)
            + "). Start services through scripts/dev/*.ps1, which scrub the environment."
        )
