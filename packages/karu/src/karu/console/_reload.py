"""``--reload``: run a long-running command in a child process, restarted when files change."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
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
_SERVER_GRACE = 3.0

RELOAD_OPTION = click.Option(
    ["--reload"],
    is_flag=True,
    help="Restart when Python code, .env or translations change (for development).",
)


class _SourceFilter(DefaultFilter):
    """Changes a restart picks up. Templates and front-end files are reloaded without one."""

    ignore_dirs = (*DefaultFilter.ignore_dirs, "storage")

    def __call__(self, change: Change, path: str) -> bool:
        name = Path(path).name
        watched = name == ".env" or name.endswith((".py", ".po"))
        return watched and super().__call__(change, path)


def reload_wanted(command: Command, c: ConsoleContext) -> bool:
    """Whether to watch and restart, which the child process itself never does."""
    in_child = os.environ.pop(_CHILD_ENV, None) is not None
    declared = RELOAD_OPTION in getattr(command, "params", ())
    return declared and not in_child and bool(c.params.get("reload"))


def _grace(command: Command, c: ConsoleContext) -> float:
    if getattr(command, "manages_lifespan", False):
        return _SERVER_GRACE
    # A worker gets the time it would get on any other stop, to finish its jobs.
    timeout = c.params.get("shutdown_timeout")
    return (c.app.config.server.shutdown_timeout if timeout is None else timeout) + 5.0


async def _start() -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable, *sys.orig_argv[1:], env={**os.environ, _CHILD_ENV: "1"}
    )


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
    root = resolve_app_root(c.app)
    grace = _grace(command, c)
    stop = asyncio.Event()
    with stop_on_signals(stop):
        c.info(f"Watching {root} for changes.")
        process = await _start()
        report = asyncio.create_task(_report_exit(process, c))
        try:
            async for changes in awatch(root, watch_filter=_SourceFilter(), stop_event=stop):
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
