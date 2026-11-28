import pytest
from habitloop_common.guard import LocalSafetyError, enforce_local_aws_guard


def test_clean_environment_passes() -> None:
    enforce_local_aws_guard({"HL_ENV": "local"})
    enforce_local_aws_guard({})  # default mode is local


@pytest.mark.parametrize(
    "env",
    [
        {"AWS_PROFILE": "any"},
        {"AWS_SESSION_TOKEN": "x"},
        {"AWS_ROLE_ARN": "x"},
        {"AWS_ACCESS_KEY_ID": "AKIAREALLOOKING"},
        {"AWS_ENDPOINT_URL": "https://dynamodb.us-east-1.amazonaws.com"},
        {"HL_DYNAMODB_ENDPOINT": "https://example.com"},
        {"HL_ENV": "prod"},
        {"HL_ENV": "aws"},
    ],
)
def test_unsafe_environments_are_refused(env: dict[str, str]) -> None:
    with pytest.raises(LocalSafetyError):
        enforce_local_aws_guard(env)


def test_local_emulator_settings_are_accepted() -> None:
    enforce_local_aws_guard(
        {
            "HL_ENV": "local",
            "AWS_ACCESS_KEY_ID": "local",
            "AWS_ENDPOINT_URL": "http://127.0.0.1:5000",
            "HL_DYNAMODB_ENDPOINT": "http://localhost:5000",
        }
    )


# ---- cloud mode (HL_ENV=aws) is an explicit opt-in that must look like a real deployment ----


def test_cloud_mode_needs_the_explicit_runtime_flag() -> None:
    with pytest.raises(LocalSafetyError, match="HL_ALLOW_AWS_RUNTIME"):
        enforce_local_aws_guard({"HL_ENV": "aws"})
    enforce_local_aws_guard({"HL_ENV": "aws", "HL_ALLOW_AWS_RUNTIME": "1"})


def test_cloud_mode_refuses_local_dummy_credentials_and_emulator_endpoints() -> None:
    base = {"HL_ENV": "aws", "HL_ALLOW_AWS_RUNTIME": "1"}
    for extra in (
        {"AWS_ACCESS_KEY_ID": "local"},
        {"HL_DYNAMODB_ENDPOINT": "http://moto:5000"},
        {"HL_SQS_ENDPOINT": "http://127.0.0.1:5000"},
        {"AWS_ENDPOINT_URL": "http://127.0.0.1:5000"},
    ):
        with pytest.raises(LocalSafetyError, match="cloud mode"):
            enforce_local_aws_guard({**base, **extra})


def test_local_mode_is_unchanged_by_the_cloud_flag() -> None:
    with pytest.raises(LocalSafetyError):
        enforce_local_aws_guard(
            {"HL_ENV": "local", "AWS_PROFILE": "x", "HL_ALLOW_AWS_RUNTIME": "1"}
        )
