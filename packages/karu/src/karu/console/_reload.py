"""``--reload``: run a long-running command in a child process, restarted when files change."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from dataclasses import replace
from pathlib import Path

import click
from watchfiles import Change, DefaultFilter, awatch

from karu._internal.fs import resolve_app_root
from karu._internal.signals import stop_on_signals
from karu.console.command import Command, ConsoleContext

__all__ = ["RELOAD_OPTION", "reload_wanted", "run_reloading"]

# Set in the child, so it runs the command instead of watching again.
_CHILD_ENV = "KARU_RELOAD_CHILD"
# A server holding an open stream would otherwise delay every restart.
_SERVER_DRAIN = 3.0
# What the child gets on top, to run its shutdown hooks before it is killed.
_HOOK_GRACE = 5.0

RELOAD_OPTION = click.Option(
    ["--reload"],
    is_flag=True,
    help="Restart when Python code, .env or translations change (for development).",
)


class _SourceFilter(DefaultFilter):
    """Changes a restart picks up. Templates and front-end files are reloaded without one."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._root = root

    def __call__(self, change: Change, path: str) -> bool:
        name = Path(path).name
        if name != ".env" and not name.endswith((".py", ".po")):
            return False
        # Only folders inside the app count: the app itself may sit under an ignored name.
        inside = os.path.relpath(path, self._root)
        if Path(inside).parts[0] == "storage":  # what the app writes while it runs
            return False
        return super().__call__(change, inside)


def reload_wanted(command: Command, c: ConsoleContext) -> bool:
    """Whether to watch and restart, which the child process itself never does."""
    in_child = os.environ.pop(_CHILD_ENV, None) is not None
    if in_child and getattr(command, "manages_lifespan", False):
        drain = min(c.app.config.server.shutdown_timeout, _SERVER_DRAIN)
        c.app.config = replace(
            c.app.config, server=replace(c.app.config.server, shutdown_timeout=drain)
        )
    declared = RELOAD_OPTION in getattr(command, "params", ())
    return declared and not in_child and bool(c.params.get("reload"))


def _child_grace(command: Command, c: ConsoleContext) -> float:
    """How long the child has to stop before it is killed."""
    configured = c.app.config.server.shutdown_timeout
    if getattr(command, "manages_lifespan", False):
        drain = min(configured, _SERVER_DRAIN)
        # Twice: open requests may take that long, and then background tasks again.
        return 2 * drain + _HOOK_GRACE
    # A worker gets the time it would get on any other stop, to finish its jobs.
    timeout = c.params.get("shutdown_timeout")
    return (configured if timeout is None else timeout) + _HOOK_GRACE


async def _start() -> asyncio.subprocess.Process:
    env = {**os.environ, _CHILD_ENV: "1"}
    return await asyncio.create_subprocess_exec(sys.executable, *sys.orig_argv[1:], env=env)


async def _stop(process: asyncio.subprocess.Process, grace: float) -> None:
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=grace)
    except TimeoutError:
        process.kill()
        await process.wait()
    except asyncio.CancelledError:
        process.kill()
        raise


async def _report_exit(process: asyncio.subprocess.Process, c: ConsoleContext) -> None:
    code = await process.wait()
    c.warning(f"The command stopped with exit code {code}. Waiting for a change.")


async def run_reloading(command: Command, c: ConsoleContext) -> int:
    """Run ``command`` again in a child process after every change, until a stop signal."""
    if "--reload" not in sys.orig_argv:
        # The child is this process's command line again, which would not be this command.
        c.error("--reload works from the command line, not from arguments given in code.")
        return 1
    root = resolve_app_root(c.app)
    grace = _child_grace(command, c)
    stop = asyncio.Event()
    with stop_on_signals(stop):
        c.info(f"Watching {root} for changes.")
        process = await _start()
        report = asyncio.create_task(_report_exit(process, c))
        try:
            watcher = awatch(
                root,
                watch_filter=_SourceFilter(root),
                stop_event=stop,
                ignore_permission_denied=True,
            )
            async for changes in watcher:
                names = sorted({os.path.relpath(path, root) for _, path in changes})
                report.cancel()
                c.info(f"Reloading: {', '.join(names[:3])} changed.")
                await _stop(process, grace)
                process = await _start()
                report = asyncio.create_task(_report_exit(process, c))
        finally:
            report.cancel()
            await _stop(process, grace)
    return 0
