"""Round 3: startup-hook scoping (NEW-9) and graceful-shutdown exit codes (NEW-10)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from karu import App, Options
from karu.config import read_testing_env
from karu.console.runner import Console
from karu.task import Tick


def _opts(**kw: Any) -> Options:
    return Options(env=read_testing_env(), **kw)


class _Cmd:
    description = "x"

    def __init__(self, name: str, **attrs: Any) -> None:
        self.name = name
        for k, v in attrs.items():
            setattr(self, k, v)

    async def handle(self, c: Any) -> int:
        return 0


async def test_startup_hooks_skip_schema_builtins_and_honour_opt_out() -> None:
    log: list[str] = []

    def reg(r: Any) -> None:
        r.on_startup(lambda: log.append("start"))
        r.on_shutdown(lambda: log.append("stop"))

    app = App(_opts(register=reg))
    con = Console(
        app,
        [
            _Cmd("custom"),
            _Cmd("optout", with_startup_hooks=False),
            _Cmd("dynamic", with_startup_hooks=lambda c: False),
        ],
    )
    assert await con.arun(["custom"]) == 0
    assert log == ["start", "stop"]  # default: hooks run (they may register queue callbacks)
    log.clear()
    for name in (
        "optout",
        "dynamic",
        "route:list",
        "migrate:status",
        "schedule:list",
        "event:list",
    ):
        await con.arun([name])
    assert log == []  # schema/introspection commands skip startup AND shutdown hooks


async def test_queue_work_runs_startup_hooks_but_route_list_does_not() -> None:
    log: list[str] = []
    app = App(_opts(register=lambda r: r.on_startup(lambda: log.append("start"))))
    await Console(app).arun(["queue:work", "--stop-when-empty"])
    assert log == ["start"]
    log.clear()
    await Console(app).arun(["route:list"])
    assert log == []


async def test_async_with_app_still_runs_hooks() -> None:
    log: list[str] = []
    app = App(_opts(register=lambda r: r.on_startup(lambda: log.append("start"))))
    async with app:
        pass
    assert log == ["start"]


_MAIN = """
import sys, karu
from karu import Options
from karu.config import read_testing_env
from karu.task import Tick
import pathlib
ready = pathlib.Path(sys.argv[1])
opts = Options(env=read_testing_env(),
               ticks=(Tick("t", 0.05, lambda: ready.write_text("1"), run_on_start=True),))
raise SystemExit(karu.run(opts, sys.argv[2:]))
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.parametrize("command", ["serve", "queue:work", "schedule:work"])
def test_graceful_sigterm_exits_zero_for_every_long_running_command(
    tmp_path: Path, command: str
) -> None:
    script = tmp_path / "main.py"
    script.write_text(textwrap.dedent(_MAIN))
    port = _free_port()
    args = [command]
    if command == "serve":
        args += ["--host=127.0.0.1", f"--port={port}"]
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, str(script), str(tmp_path / "ready"), *args],
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if command == "serve":
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    pass
            elif (tmp_path / "ready").exists():
                time.sleep(0.5)  # let the command install its signal handlers
                break
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=15)
        out = proc.stdout.read().decode() if proc.stdout else ""
        assert code == 0, out
    finally:
        if proc.stdout:
            proc.stdout.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()


async def test_tick_placement_by_process_kind() -> None:
    hits: list[str] = []
    ticks = (
        Tick("all", 60, lambda: hits.append("all"), run_on_start=True),
        Tick("sched", 60, lambda: hits.append("sched"), run_on_start=True, processes=("schedule",)),
        Tick("q", 60, lambda: hits.append("q"), run_on_start=True, processes=("serve", "queue")),
    )

    async def run(kind: str | None) -> list[str]:
        hits.clear()
        app = App(_opts(ticks=ticks))
        async with app:
            app.start_ticks(kind)
            await asyncio.sleep(0.05)
        return sorted(hits)

    assert await run("schedule") == ["all", "sched"]
    assert await run("queue") == ["all", "q"]
    assert await run("serve") == ["all", "q"]
    assert await run("custom") == ["all"]
    assert await run(None) == ["all", "q", "sched"]


async def test_console_commands_use_their_process_kind() -> None:
    hits: list[str] = []
    ticks = (
        Tick("sched", 60, lambda: hits.append("sched"), run_on_start=True, processes=("schedule",)),
        Tick("w", 60, lambda: hits.append("w"), run_on_start=True, processes=("worker-x",)),
    )
    app = App(_opts(ticks=ticks))

    class _Slow(_Cmd):
        async def handle(self, c: Any) -> int:
            await asyncio.sleep(0.05)
            return 0

    con = Console(app, [_Slow("worker-x", with_ticks=True)])
    await con.arun(["worker-x"])
    assert hits == ["w"]


def test_tick_processes_validation() -> None:
    assert Tick("a", 1, lambda: None, processes="serve").processes == ("serve",)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValueError, match="processes"):
        Tick("a", 1, lambda: None, processes=())
