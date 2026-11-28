"""Metrics abstraction. Emits CloudWatch Embedded Metric Format (EMF) JSON lines to stdout.

Nothing here calls CloudWatch or any AWS API: in AWS the awslogs driver would turn these log lines
into metrics; locally they are just log lines. Tests inject :class:`RecordingMetrics`.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Protocol

NAMESPACE = "HabitLoop"


class Metrics(Protocol):
    def emit(self, name: str, value: float = 1, **dimensions: str) -> None: ...


class EmfMetrics:
    def __init__(self, service: str, stream=None) -> None:  # type: ignore[no-untyped-def]
        self._service = service
        self._stream = stream

    def emit(self, name: str, value: float = 1, **dimensions: str) -> None:
        dims = {"Service": self._service, **dimensions}
        record = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": NAMESPACE,
                        "Dimensions": [list(dims)],
                        "Metrics": [{"Name": name, "Unit": "Count"}],
                    }
                ],
            },
            **dims,
            name: value,
        }
        out = self._stream or sys.stdout
        out.write(json.dumps(record) + "\n")
        out.flush()


class RecordingMetrics:
    """Test double that stores emitted metrics."""

    def __init__(self) -> None:
        self.events: list[tuple[str, float, dict[str, str]]] = []

    def emit(self, name: str, value: float = 1, **dimensions: str) -> None:
        self.events.append((name, value, dimensions))

    def names(self) -> list[str]:
        return [e[0] for e in self.events]
