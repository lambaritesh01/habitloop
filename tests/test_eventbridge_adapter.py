"""EventBridge transport adapter: contract behaviour against SDK stubs and an in-process emulator. NOT a validation of AWS.

These tests prove how the adapter maps envelopes and reacts to PutEvents responses (including a 200 response whose
entry failed). They never open a network connection and say nothing about IAM, bus policies, rules, targets, quotas or
throttling in a real account: that stays cloud-gated.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber
from habitloop_common.eventbridge import (
    MAX_ENTRY_BYTES,
    EventBridgeTransport,
    build_eventbridge_transport,
)
from habitloop_common.eventbus import DeliveryError
from habitloop_common.guard import LocalSafetyError

ENVELOPE: dict[str, Any] = {
    "event_id": "6b1f2f0e-6a52-4f55-9a43-3c6e7c1c6a11",
    "type": "integration.event.received",
    "version": 1,
    "tenant_id": "0b3a6f0e-1111-4f55-9a43-3c6e7c1c6a11",
    "correlation_id": "corr-eb-0001",
    "occurred_at": "2026-12-05T10:00:00+00:00",
    "data": {"raw_event_id": "r1"},
}


def client() -> Any:
    return boto3.client(
        "events", region_name="us-east-1", aws_access_key_id="local", aws_secret_access_key="local"
    )


def transport(c: Any) -> EventBridgeTransport:
    return EventBridgeTransport(c, "habitloop-bus", "integration")


def test_the_application_event_id_and_correlation_travel_in_the_detail_not_the_transport_id() -> (
    None
):
    c = client()
    with Stubber(c) as stub:
        stub.add_response(
            "put_events", {"FailedEntryCount": 0, "Entries": [{"EventId": "aws-generated-1"}]}
        )
        status = transport(c).deliver(ENVELOPE)
    assert status == "aws-generated-1" != ENVELOPE["event_id"]


def test_entry_mapping_source_detail_type_bus_time_and_full_envelope() -> None:
    entry = transport(client()).entry(ENVELOPE)
    assert (
        entry["Source"] == "habitloop.integration"
        and entry["DetailType"] == "integration.event.received"
    )
    assert entry["EventBusName"] == "habitloop-bus" and entry["Time"] == datetime(
        2026, 12, 5, 10, 0, tzinfo=UTC
    )
    detail = json.loads(entry["Detail"])
    assert (
        detail == ENVELOPE
        and detail["event_id"] == ENVELOPE["event_id"]
        and detail["correlation_id"] == "corr-eb-0001"
    )


def test_a_successful_publication_returns_the_eventbridge_event_id() -> None:
    c = client()
    with Stubber(c) as stub:
        stub.add_response(
            "put_events",
            {
                "FailedEntryCount": 0,
                "Entries": [{"EventId": "11111111-2222-3333-4444-555555555555"}],
            },
            expected_params={"Entries": [transport(c).entry(ENVELOPE)]},
        )
        assert transport(c).deliver(ENVELOPE) == "11111111-2222-3333-4444-555555555555"
        stub.assert_no_pending_responses()


def test_a_200_response_with_a_failed_entry_is_not_a_success() -> None:
    c = client()
    with Stubber(c) as stub:
        stub.add_response(
            "put_events",
            {
                "FailedEntryCount": 1,
                "Entries": [{"ErrorCode": "ThrottlingException", "ErrorMessage": "secret detail"}],
            },
        )
        with pytest.raises(DeliveryError) as exc:
            transport(c).deliver(ENVELOPE)
    assert "ThrottlingException" in str(exc.value) and "secret detail" not in str(exc.value)


@pytest.mark.parametrize(
    "response",
    [
        {"FailedEntryCount": 0, "Entries": []},
        {"FailedEntryCount": 0, "Entries": [{}]},
        {"FailedEntryCount": 0, "Entries": [{"EventId": "a"}, {"EventId": "b"}]},
    ],
)
def test_malformed_or_unexpected_responses_are_not_acknowledged(response: dict[str, Any]) -> None:
    c = client()
    with Stubber(c) as stub:
        stub.add_response("put_events", response)
        with pytest.raises(DeliveryError):
            transport(c).deliver(ENVELOPE)


def test_service_and_network_errors_are_delivery_failures_that_keep_the_outbox_row() -> None:
    c = client()
    with Stubber(c) as stub:
        stub.add_client_error(
            "put_events", service_error_code="InternalException", http_status_code=500
        )
        with pytest.raises(DeliveryError, match="InternalException"):
            transport(c).deliver(ENVELOPE)

    class Broken:
        def put_events(self, *, Entries: list[dict[str, Any]]) -> dict[str, Any]:
            from botocore.exceptions import EndpointConnectionError

            raise EndpointConnectionError(endpoint_url="http://127.0.0.1:9")

    with pytest.raises(DeliveryError, match="EndpointConnectionError"):
        EventBridgeTransport(Broken(), "habitloop-bus", "integration").deliver(ENVELOPE)


def test_an_oversized_event_is_refused_before_any_call() -> None:
    big = {**ENVELOPE, "data": {"blob": "x" * (MAX_ENTRY_BYTES + 10)}}

    class Never:
        def put_events(self, *, Entries: list[dict[str, Any]]) -> dict[str, Any]:
            raise AssertionError("must not be called")

    with pytest.raises(DeliveryError, match="too large"):
        EventBridgeTransport(Never(), "habitloop-bus", "integration").deliver(big)


def test_the_adapter_works_against_an_in_process_emulator_and_publishes_one_entry() -> None:
    from moto import mock_aws

    with mock_aws():
        c = client()
        c.create_event_bus(Name="habitloop-bus")
        t = transport(c)
        first, second = (
            t.deliver(ENVELOPE),
            t.deliver({**ENVELOPE, "event_id": "6b1f2f0e-6a52-4f55-9a43-3c6e7c1c6a12"}),
        )
    assert first and second and first != second and t.name == "eventbridge"


# ---- the local-versus-cloud boundary fails closed ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "HL_EVENT_BUS_NAME"),
        ({"HL_EVENT_BUS_NAME": "b"}, "loopback"),
        (
            {
                "HL_EVENT_BUS_NAME": "b",
                "AWS_ENDPOINT_URL_EVENTS": "https://events.eu-west-1.amazonaws.com",
            },
            "loopback",
        ),
        ({"HL_EVENT_BUS_NAME": "b", "HL_ENV": "aws"}, "HL_ALLOW_AWS_PUBLISH"),
        (
            {"HL_EVENT_BUS_NAME": "b", "HL_ENV": "aws", "HL_ALLOW_AWS_PUBLISH": "yes"},
            "HL_ALLOW_AWS_PUBLISH",
        ),
        ({"HL_EVENT_BUS_NAME": "b", "HL_ENV": "prod"}, "unknown"),
    ],
)
def test_the_factory_refuses_unsafe_configurations(env: dict[str, str], message: str) -> None:
    with pytest.raises(LocalSafetyError, match=message):
        build_eventbridge_transport(env, service="integration")


def test_the_factory_builds_only_for_a_loopback_emulator_or_an_injected_client() -> None:
    env = {"HL_EVENT_BUS_NAME": "b", "AWS_ENDPOINT_URL_EVENTS": "http://127.0.0.1:5000"}
    t = build_eventbridge_transport(env, client=client(), service="integration")
    assert t.name == "eventbridge"
    with pytest.raises(ValueError, match="bus_name"):
        EventBridgeTransport(client(), "", "integration")


def test_the_startup_guard_refuses_aws_mode_without_the_explicit_runtime_flag() -> None:
    from habitloop_common.guard import enforce_local_aws_guard

    with pytest.raises(LocalSafetyError, match="not enabled"):
        enforce_local_aws_guard({"HL_ENV": "aws"})
