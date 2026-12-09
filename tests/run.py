"""Run unit tests in a disposable source-only checkout, never against live data."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ignored(directory: str, names: list[str]) -> set[str]:
    skipped = set()
    for name in names:
        path = Path(directory) / name
        if name in {"__pycache__", ".git", "data", "runtime"} and path.is_dir():
            skipped.add(name)
        elif name != ".env.example" and (
            name == ".env" or name.startswith(".env.") or name.endswith(".env")
        ):
            skipped.add(name)
        elif path.suffix in {".pyc", ".pt", ".safetensors", ".bin", ".db"}:
            skipped.add(name)
    return skipped


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        arguments = ["discover", "-s", "tests", "-v"]
    with tempfile.TemporaryDirectory(prefix="liuli-unit-") as temporary:
        sandbox = Path(temporary) / "project"
        sandbox.mkdir()
        for name in ("app", "contracts", "services", "tests", "static", "docs", "requirements"):
            shutil.copytree(ROOT / name, sandbox / name, ignore=_ignored)
        for name in (
            ".env.example", "Dockerfile", "requirements.txt", "pyproject.toml",
            "docker-compose.yml",
        ):
            shutil.copy2(ROOT / name, sandbox / name)
        (sandbox / ".liuli-test-sandbox").write_text("disposable source-only checkout\n")
        home = Path(temporary) / "home"
        home.mkdir()
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(home),
            "PYTHONPATH": str(sandbox),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LIULI_TEST_ROOT": str(sandbox),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        }
        process = subprocess.run(
            [sys.executable, "-m", "unittest", *arguments],
            cwd=sandbox,
            env=environment,
            check=False,
        )
        return process.returncode


if __name__ == "__main__":
    raise SystemExit(main())
