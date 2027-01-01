"""``--reload`` restarts a long-running command, and "Listening on" waits for the bind."""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from queue import Empty, Queue

import pytest
from rich.console import Console as RichConsole
from watchfiles import Change

from karu import App, Options
from karu.config.env import read_testing_env
from karu.console import Console
from karu.console._reload import _CHILD_ENV, _SERVER_DRAIN, _SourceFilter, reload_wanted
from karu.console._serve import shown_host
from karu.console.builtin import ServeCommand
from karu.console.command import ConsoleContext
from karu.queue.commands import QueueWorkCommand

_APP = """
import karu
from karu import Options

if __name__ == "__main__":
    raise SystemExit(karu.run(Options(base_path={base!r})))
"""


class _Output:
    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.seen: list[str] = []
        self._lines: Queue[str] = Queue()
        threading.Thread(target=self._read, args=(process,), daemon=True).start()

    def _read(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            self._lines.put(line)

    def wait_for(self, text: str, timeout: float = 30.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self._lines.get(timeout=0.2)
            except Empty:
                continue
            self.seen.append(line)
            if text in line:
                return line
        raise AssertionError(f"{text!r} not printed; got: {''.join(self.seen)}")


def _start(root: Path, *args: str) -> subprocess.Popen[str]:
    env = {**os.environ, "APP_ENV": "local", "APP_URL": "http://localhost:8000"}
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "main.py", *args],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="uses POSIX signals")
@pytest.mark.parametrize(
    ("args", "ready"),
    [(("serve", "--port", "0"), "Listening on"), (("queue:work",), "Processing jobs")],
)
def test_reload_restarts_after_a_change_and_stops_on_sigterm(
    tmp_path: Path, args: tuple[str, ...], ready: str
) -> None:
    if args[0] == "queue:work":
        (tmp_path / ".env").write_text("QUEUE_DRIVER=memory\n")
    (tmp_path / "main.py").write_text(_APP.format(base=str(tmp_path)))
    process = _start(tmp_path, *args, "--reload")
    try:
        output = _Output(process)
        output.wait_for(ready)
        (tmp_path / "helpers.py").write_text("VALUE = 1\n")
        output.wait_for("Reloading: helpers.py changed.")
        output.wait_for(ready)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 0
    finally:
        process.kill()
        process.wait()
        assert process.stdout is not None
        process.stdout.close()


@pytest.mark.parametrize(
    ("path", "watched"),
    [
        ("app/routes.py", True),
        (".env", True),
        ("locales/fr/LC_MESSAGES/messages.po", True),
        ("resources/views/app.html", False),
        ("storage/generated.py", False),
        ("app/storage/disks.py", True),
        (".venv/lib/thing.py", False),
    ],
)
def test_reload_watches_what_a_restart_picks_up(path: str, watched: bool) -> None:
    root = Path("/srv/storage/app")
    assert _SourceFilter(root)(Change.modified, str(root / path)) is watched


async def test_reload_is_refused_for_arguments_given_in_code(tmp_path: Path) -> None:
    out = io.StringIO()
    app = App(Options(base_path=tmp_path, env=read_testing_env()))
    console = Console(app=app, console=RichConsole(file=out, force_terminal=False))
    assert await console.arun(("serve", "--reload")) == 1
    assert "from the command line" in out.getvalue()


@pytest.mark.parametrize(
    ("host", "app_url", "shown"),
    [
        ("127.0.0.1", "http://localhost:8000", "localhost"),
        ("0.0.0.0", "http://localhost", "localhost"),  # noqa: S104
        ("127.0.0.1", "https://example.com", "127.0.0.1"),
        ("::1", "http://localhost", "[::1]"),
    ],
)
def test_printed_host_matches_app_url_when_it_reaches_the_server(
    host: str, app_url: str, shown: str
) -> None:
    assert shown_host(host, app_url) == shown


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(30.0, _SERVER_DRAIN), (1.0, 1.0)],
)
def test_reload_child_caps_server_shutdown_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: float, expected: float
) -> None:
    app = App(
        Options(
            base_path=tmp_path,
            env=read_testing_env(),
            configure=lambda cfg, _: replace(
                cfg, server=replace(cfg.server, shutdown_timeout=configured)
            ),
        )
    )
    ctx = ConsoleContext(
        app=app,
        console=RichConsole(file=io.StringIO(), force_terminal=False),
        params={"reload": True},
    )
    monkeypatch.setenv(_CHILD_ENV, "1")
    assert reload_wanted(ServeCommand(), ctx) is False
    assert app.config.server.shutdown_timeout == expected


def test_reload_child_keeps_worker_shutdown_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = App(
        Options(
            base_path=tmp_path,
            env=read_testing_env(),
            configure=lambda cfg, _: replace(
                cfg, server=replace(cfg.server, shutdown_timeout=30.0)
            ),
        )
    )
    ctx = ConsoleContext(
        app=app,
        console=RichConsole(file=io.StringIO(), force_terminal=False),
        params={"reload": True},
    )
    monkeypatch.setenv(_CHILD_ENV, "1")
    assert reload_wanted(QueueWorkCommand(), ctx) is False
    assert app.config.server.shutdown_timeout == 30.0
