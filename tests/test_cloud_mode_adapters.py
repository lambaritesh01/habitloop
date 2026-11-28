"""Cloud-mode adapters (deployed only): the local fail-closed behaviour must stay, the explicit opt-in must work."""

from __future__ import annotations

import pytest
from habitloop_common.guard import LocalSafetyError, cloud_mode
from habitloop_common.sqs import build_sqs_client


def test_cloud_mode_needs_both_variables() -> None:
    assert cloud_mode({"HL_ENV": "aws", "HL_ALLOW_AWS_RUNTIME": "1"}) is True
    assert cloud_mode({"HL_ENV": "aws"}) is False
    assert cloud_mode({"HL_ENV": "local", "HL_ALLOW_AWS_RUNTIME": "1"}) is False
    assert cloud_mode({}) is False


def test_sqs_client_still_refuses_aws_without_the_opt_in_or_with_an_emulator_endpoint() -> None:
    with pytest.raises(LocalSafetyError):
        build_sqs_client({"HL_ENV": "aws"})
    with pytest.raises(LocalSafetyError):
        build_sqs_client(
            {
                "HL_ENV": "aws",
                "HL_ALLOW_AWS_RUNTIME": "1",
                "HL_SQS_ENDPOINT": "http://127.0.0.1:5000",
            }
        )
    with pytest.raises(LocalSafetyError):  # local mode keeps requiring a loopback emulator
        build_sqs_client({"HL_ENV": "local"})


def test_sqs_client_in_cloud_mode_is_a_real_regional_client_without_an_endpoint_override() -> None:
    client = build_sqs_client(
        {"HL_ENV": "aws", "HL_ALLOW_AWS_RUNTIME": "1", "AWS_REGION": "us-east-1"}
    )
    assert client.meta.region_name == "us-east-1"
    assert client.meta.endpoint_url.endswith("amazonaws.com")


def test_analytics_clients_follow_the_same_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    from hl_analytics.aws import dynamodb_client

    monkeypatch.delenv("HL_ENV", raising=False)
    monkeypatch.delenv("HL_ALLOW_AWS_RUNTIME", raising=False)
    with pytest.raises(LocalSafetyError):
        dynamodb_client(None)  # local mode: an explicit loopback endpoint is required
    monkeypatch.setenv("HL_ENV", "aws")
    monkeypatch.setenv("HL_ALLOW_AWS_RUNTIME", "1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    assert dynamodb_client(None).meta.endpoint_url.endswith("amazonaws.com")
