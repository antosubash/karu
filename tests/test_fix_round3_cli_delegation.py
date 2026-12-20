"""`karu <app command>` inside a project runs the app's own CLI (round-2 ledgerline NEW-2).

The docs recommend `exec .venv/bin/karu queue:work` for supervisors; the standalone `karu`
binary used to answer "No such command". It now execs `python main.py <args>` (or the file
named by $KARU_APP), replacing itself so signals reach the worker directly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from karu.cli import app_entry

KARU_BIN = Path(sys.executable).with_name("karu")

_APP = """
import sys
print("APP", sys.argv[1:])
"""


def test_app_entry_prefers_karu_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert app_entry(tmp_path) is None
    (tmp_path / "main.py").write_text(_APP)
    assert app_entry(tmp_path) == tmp_path / "main.py"
    (tmp_path / "cli.py").write_text(_APP)
    monkeypatch.setenv("KARU_APP", "cli.py")
    assert app_entry(tmp_path) == tmp_path / "cli.py"


@pytest.mark.skipif(not KARU_BIN.exists() or shutil.which("true") is None, reason="needs karu")
def test_karu_binary_delegates_unknown_commands_to_app(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text(_APP)
    env = {k: v for k, v in os.environ.items() if k != "KARU_APP"}
    res = subprocess.run(  # noqa: S603 - fixed argv: the installed karu script
        [str(KARU_BIN), "queue:work", "--once"], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert res.returncode == 0, res.stderr
    assert "APP ['queue:work', '--once']" in res.stdout
    # standalone commands still run in the framework CLI, not the app
    res = subprocess.run(  # noqa: S603 - fixed argv: the installed karu script
        [str(KARU_BIN), "--version"], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert res.returncode == 0 and "APP" not in res.stdout


@pytest.mark.skipif(not KARU_BIN.exists(), reason="needs karu")
def test_karu_binary_outside_a_project_still_reports_unknown_command(tmp_path: Path) -> None:
    res = subprocess.run(  # noqa: S603 - fixed argv: the installed karu script
        [str(KARU_BIN), "queue:work"], cwd=tmp_path, capture_output=True, text=True, timeout=30
    )
    assert res.returncode != 0
    assert "No such command" in res.stderr


def test_command_flags_are_available_on_context_options() -> None:
    """Round-1 pulse #12: custom commands read their own flags from ``c.options``."""
    import asyncio

    from karu.console import Command, Console, ConsoleContext, parse_options

    assert parse_options(["--sync", "--limit=5", "pos", "-v", "--", "--after"]) == {
        "sync": True,
        "limit": "5",
        "v": True,
    }

    seen: dict[str, object] = {}

    class Flags(Command):
        name = "demo:flags"
        description = "echo options"

        async def handle(self, c: ConsoleContext) -> int:
            seen.update(c.options)
            seen["args"] = c.args
            return 0

    runner = Console(commands=[Flags()], defaults=[])
    assert asyncio.run(runner.arun(["demo:flags", "--sync", "--limit=5", "pos"])) == 0
    assert seen["sync"] is True and seen["limit"] == "5"
    assert seen["args"] == ("--sync", "--limit=5", "pos")  # args unchanged (back-compat)
    assert seen["show"] is False and seen["isolated"] is False  # framework keys still present
