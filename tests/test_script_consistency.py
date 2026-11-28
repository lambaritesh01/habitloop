"""Keep the PowerShell dev scripts in sync with the Python service registry."""

import re
from pathlib import Path

from habitloop_common.config import SERVICES

COMMON = Path(__file__).resolve().parents[1] / "scripts" / "dev" / "_common.ps1"


def test_ps1_service_ports_match_registry() -> None:
    text = COMMON.read_text(encoding="utf-8")
    block = re.search(r"\$script:Services\s*=\s*\[ordered\]@\{(.*?)\}", text, re.S)
    assert block, "service table not found in _common.ps1"
    declared = {k: int(v) for k, v in re.findall(r"(\w+)\s*=\s*(\d+)", block.group(1))}
    assert declared == {s.slug: s.port for s in SERVICES.values()}


def test_ps1_schema_table_matches_registry() -> None:
    text = COMMON.read_text(encoding="utf-8")
    block = re.search(r"\$script:Schemas\s*=\s*\[ordered\]@\{(.*?)\}", text, re.S)
    assert block
    declared = dict(re.findall(r"(\w+)\s*=\s*'(\w+)'", block.group(1)))
    assert declared == {s.slug: s.schema for s in SERVICES.values() if s.schema}


def test_service_ports_are_unique() -> None:
    ports = [s.port for s in SERVICES.values()]
    assert len(ports) == len(set(ports))
