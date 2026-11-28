# ruff: noqa: E501
"""Build the two Lambda deployment packages locally (no AWS call, nothing is uploaded).

* frontend: the SvelteKit adapter-node build + production dependencies + the Web Function entry file (nodejs24.x, arm64).
  Run `scripts/dev/frontend.ps1 build` first.
* events: the partner-event processor (hl_integration + habitloop_common + locked dependencies built for Linux x86_64,
  Python 3.14) for the EventBridge-triggered Lambda.

Output goes to a directory OUTSIDE the repository (default: %LOCALAPPDATA%/NAGP-AWS/habitloop/packages). Usage:
    python scripts/deploy/build_packages.py frontend|events|all [--out DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def default_out() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "NAGP-AWS" / "habitloop" if base else Path.home() / ".habitloop"
    return root / "packages"


def zip_dir(stage: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(stage.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                z.write(path, path.relative_to(stage).as_posix())
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    unzipped = sum(p.stat().st_size for p in stage.rglob("*") if p.is_file())
    print(
        f"{target.name}: {target.stat().st_size / 1e6:.1f} MB zipped, {unzipped / 1e6:.1f} MB unzipped, sha256 {digest}"
    )


def build_frontend(out: Path) -> Path:
    fe = REPO / "frontend"
    if not (fe / "build" / "index.js").is_file():
        raise SystemExit("frontend/build is missing: run scripts/dev/frontend.ps1 build first")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "pkg"
        stage.mkdir()
        shutil.copytree(fe / "build", stage / "build")
        shutil.copy(fe / "package.json", stage / "package.json")
        shutil.copy(fe / "package-lock.json", stage / "package-lock.json")
        shutil.copy(fe / "deploy" / "lambda-web" / "index.js", stage / "index.js")
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        if not npm:
            raise SystemExit("npm not found")
        # production dependencies only, exactly as locked; native modules (none expected) would need linux-arm64 builds
        subprocess.run(
            [npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=stage,
            check=True,
        )
        for junk in ("package-lock.json",):
            (stage / junk).unlink(missing_ok=True)
        target = out / "habitloop-frontend.zip"
        zip_dir(stage, target)
    return target


def build_events(out: Path) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv not found")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "pkg"
        stage.mkdir()
        req = Path(tmp) / "requirements.txt"
        exported = subprocess.run(
            [
                uv,
                "export",
                "--frozen",
                "--no-dev",
                "--no-emit-workspace",
                "--no-hashes",
                "--package",
                "habitloop-integration",
            ],
            cwd=REPO,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        req.write_text(exported, encoding="utf-8")
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--quiet",
                "--target",
                str(stage),
                "-r",
                str(req),
                "--python-platform",
                "x86_64-manylinux_2_28",
                "--python-version",
                "3.14",
                "--only-binary",
                ":all:",
            ],
            check=True,
        )
        shutil.copytree(
            REPO / "libs" / "habitloop_common" / "habitloop_common", stage / "habitloop_common"
        )
        shutil.copytree(
            REPO / "services" / "integration" / "hl_integration", stage / "hl_integration"
        )
        target = out / "habitloop-lambdas.zip"
        zip_dir(stage, target)
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["frontend", "events", "all"])
    ap.add_argument("--out", type=Path, default=default_out())
    a = ap.parse_args()
    if a.what in ("frontend", "all"):
        build_frontend(a.out)
    if a.what in ("events", "all"):
        build_events(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
