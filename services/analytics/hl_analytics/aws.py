"""boto3 clients for the LOCAL emulator only (fail closed: a non-loopback endpoint is refused)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from habitloop_common.guard import LocalSafetyError, cloud_mode

_LOOPBACK = {"127.0.0.1", "localhost", "::1", "moto"}


def _client(service: str, endpoint: str | None) -> Any:
    if cloud_mode() and not endpoint:  # deliberate cloud deployment: real AWS through the task role
        import os

        return boto3.client(
            service,
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
            config=Config(connect_timeout=3, read_timeout=25, retries={"max_attempts": 3}),
        )
    if not endpoint or (urlparse(endpoint).hostname or "").lower() not in _LOOPBACK:
        raise LocalSafetyError(f"{service}: an explicit loopback emulator endpoint is required")
    return boto3.client(
        service,
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",  # noqa: S106 - dummy emulator credential
        config=Config(connect_timeout=3, read_timeout=25, retries={"max_attempts": 1}),
    )


def dynamodb_client(endpoint: str | None) -> Any:
    return _client("dynamodb", endpoint)


def sqs_client(endpoint: str | None) -> Any:
    return _client("sqs", endpoint)
