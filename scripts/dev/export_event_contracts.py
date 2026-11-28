"""Export the Activity, Challenge and Integration event JSON Schemas (deterministic)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "contracts" / "events"


def generate() -> dict[str, str]:
    from hl_activity.events import json_schemas as activity
    from hl_challenge.events import json_schemas as challenge
    from hl_integration.events import json_schemas as integration

    return {
        f"{name}.v1.schema.json": json.dumps(schema, indent=2, sort_keys=True) + "\n"
        for module in (activity, challenge, integration)
        for name, schema in module().items()
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for filename, body in generate().items():
        (OUT / filename).write_text(body, encoding="utf-8", newline="\n")
        print(f"wrote contracts/events/{filename}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
