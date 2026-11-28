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
