"""Runs commands in apps that a test has just made."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("APP_", "DB_", "PYTEST_"))}
    return subprocess.run(  # noqa: S603
        cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=300, check=False
    )


def cli(target: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run one of the app's console commands."""
    return run([sys.executable, "main.py", *args], target)


def assert_checks_pass(target: Path) -> None:
    """The app's own tests, lint rules, format and types."""
    python = [sys.executable, "-m"]
    commands = [
        [*python, "pytest", "-q", "-p", "no:randomly"],
        [*python, "ruff", "check", "--no-cache", "."],
        [*python, "ruff", "format", "--check", "--no-cache", "."],
    ]
    ty = shutil.which("ty", path=str(Path(sys.executable).parent))
    if ty is not None:
        commands.append([ty, "check", "--python", sys.executable, "."])
    for command in commands:
        done = run(command, target)
        assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
