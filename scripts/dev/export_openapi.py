"""Export the service OpenAPI documents to docs/openapi/ (deterministic)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "docs" / "openapi"


def generate_user() -> str:
    from hl_user.main import create_app  # imported lazily: the guard runs at app creation

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def generate_activity() -> str:
    from hl_activity.main import create_app

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def generate_challenge() -> str:
    from hl_challenge.main import create_app

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def generate_integration() -> str:
    from hl_integration.main import create_app

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n"


def generate_analytics() -> str:
    from hl_analytics.main import create_app

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + chr(10)


def generate_recommendation() -> str:
    from hl_recommendation.main import create_app

    return json.dumps(create_app().openapi(), indent=2, sort_keys=True) + chr(10)


TARGETS = {
    "user-service.json": generate_user,
    "activity-service.json": generate_activity,
    "challenge-service.json": generate_challenge,
    "integration-service.json": generate_integration,
    "analytics-service.json": generate_analytics,
    "recommendation-service.json": generate_recommendation,
}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, build in TARGETS.items():
        (OUT / name).write_text(build(), encoding="utf-8", newline="\n")
        print(f"wrote docs/openapi/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
