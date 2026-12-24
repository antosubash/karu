"""Command-line entrypoint for Karu."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import click
from rich.console import Console as RichConsole

from karu import __version__
from karu.console._click import build_command
from karu.console.builtin import standalone_commands
from karu.console.command import Command
from karu.console.runner import Console

__all__ = ["APP_ENTRY_ENV", "DEFAULT_APP_ENTRY", "app_entry", "main"]


def _console() -> Console:
    rich_console = RichConsole(file=sys.stdout, force_terminal=False, no_color=True)
    return Console(console=rich_console, defaults=standalone_commands())


APP_ENTRY_ENV = "KARU_APP"
DEFAULT_APP_ENTRY = "main.py"


def app_entry(cwd: Path | None = None) -> Path | None:
    """Return the app's CLI entry file: ``$KARU_APP`` or ``./main.py`` (None when absent)."""
    base = Path.cwd() if cwd is None else cwd
    named = os.environ.get(APP_ENTRY_ENV)
    candidate = base / (named if named else DEFAULT_APP_ENTRY)
    return candidate if candidate.is_file() else None


def _is_karu_script() -> bool:
    """Only the real ``karu`` console script delegates (never in-process CLI test runners)."""
    return Path(sys.argv[0]).stem == "karu"


class _KaruGroup(click.Group):
    """Standalone commands run here; anything else is handed to the app's own entry file.

    ``karu queue:work`` inside a project ``exec``s ``python main.py queue:work`` (like
    ``php artisan``), replacing this process so supervisors' signals reach the worker.
    """

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        name = args[0] if args else None
        if name is not None and _is_karu_script() and self.get_command(ctx, name) is None:
            entry = app_entry()
            if entry is not None:
                # The user ran `karu` in their own project: run its entry file, like artisan.
                os.execv(sys.executable, [sys.executable, str(entry), *args])  # noqa: S606
        return super().resolve_command(ctx, args)


@click.group(cls=_KaruGroup, help="Karu full-stack Python web framework CLI.")
@click.version_option(version=__version__, prog_name="karu")
def main() -> None:
    """Root CLI group for Karu commands."""


def _add_standalone(command: Command) -> None:
    def run(**params: Any) -> None:
        raise SystemExit(asyncio.run(_console().execute(command, params)))

    main.add_command(build_command(command, callback=run))


for _command in standalone_commands():
    _add_standalone(_command)
