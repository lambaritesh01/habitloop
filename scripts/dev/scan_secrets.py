"""Pre-commit hygiene scan: secrets, private keys, account identifiers, personal/corporate strings.

Scans every file Git would add (tracked + untracked, honouring .gitignore). Sensitive literals that
must never appear in the repository (e.g. real account ids) are NOT stored here: put one regex per
line in the untracked file named by HL_SCAN_EXTRA (default:
%LOCALAPPDATA%/NAGP-AWS/habitloop/secrets/scan-extra-patterns.txt).

Exit code 0 = clean, 1 = findings.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SELF = {"scripts/dev/scan_secrets.py"}
# Files that legitimately contain "banned" words as test data.
EXEMPT_PATH_RULES = {"tests/test_compose_static.py": {"personal-path"}}

RULES: dict[str, re.Pattern[str]] = {
    "aws-access-key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "aws-arn-with-account": re.compile(r"arn:aws:[a-z0-9-]*:[a-z0-9-]*:\d{12}:"),
    "personal-path": re.compile(r"(?i:c:\\users\\)|/Users/[A-Za-z]|(?i:onedrive\s*-)"),
    "hardcoded-credential": re.compile(
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*(?!:')[:=]\s*['\"](?![${<])[^'\"\s]{8,}['\"]"
    ),
}


def candidate_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPO,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8", "replace")
    return [REPO / p for p in out.split("\0") if p]


def runtime_identity_rules() -> dict[str, re.Pattern[str]]:
    """Identity strings come from the machine at scan time, never from tracked source."""
    rules: dict[str, re.Pattern[str]] = {}
    home = Path.home().name
    if len(home) >= 4:
        rules["local-user-name"] = re.compile(re.escape(home), re.I)
    domain = os.environ.get("USERDNSDOMAIN", "").strip().lower()
    if domain and "." in domain:
        rules["directory-domain"] = re.compile("@" + re.escape(domain) + r"\b", re.I)
    return rules


def extra_rules() -> dict[str, re.Pattern[str]]:
    default = (
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "NAGP-AWS"
        / "habitloop"
        / "secrets"
        / "scan-extra-patterns.txt"
    )
    path = Path(os.environ.get("HL_SCAN_EXTRA", default))
    if not path.is_file():
        print(f"note: no extra pattern file at {path} (account-id checks skipped)")
        return {}
    rules = {}
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip() and not line.startswith("#"):
            rules[f"local-pattern-{i}"] = re.compile(line.strip())
    return rules


def main() -> int:
    rules = {**RULES, **runtime_identity_rules(), **extra_rules()}
    findings: list[str] = []
    files = candidate_files()
    for path in files:
        rel = path.relative_to(REPO).as_posix()
        if rel in SELF or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary / unreadable
        for name, pattern in rules.items():
            if name in EXEMPT_PATH_RULES.get(rel, set()):
                continue
            for m in pattern.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                findings.append(f"{rel}:{line_no}: [{name}]")
    print(f"scanned {len(files)} files with {len(rules)} rules")
    for f in findings:
        print("FINDING", f)
    print("CLEAN" if not findings else f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
