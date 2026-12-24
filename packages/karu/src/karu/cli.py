"""Command-line entrypoint for Karu."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import click
from rich.console import Console as RichConsole

from karu import __version__
from karu.console.builtin import standalone_commands
from karu.console.runner import Console
from karu.scaffold._common import DB_CHOICES
from karu.scaffold.source import KARU_SOURCE_HELP

__all__ = ["APP_ENTRY_ENV", "DEFAULT_APP_ENTRY", "app_entry", "main"]


def _run_console(argv: list[str]) -> int:
    rich_console = RichConsole(
        file=sys.stdout,
        force_terminal=False,
        no_color=True,
    )
    runner = Console(console=rich_console, defaults=standalone_commands())
    return asyncio.run(runner.arun(argv))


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

    ``karu queue:work`` inside a project ``exec``s ``python main.py queue:work``,
    replacing this process so supervisors' signals reach the worker.
    """

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        name = args[0] if args else None
        if name is not None and _is_karu_script() and self.get_command(ctx, name) is None:
            entry = app_entry()
            if entry is not None:
                # The user ran `karu` in their own project: run its entry file.
                os.execv(sys.executable, [sys.executable, str(entry), *args])  # noqa: S606
        return super().resolve_command(ctx, args)


@click.group(cls=_KaruGroup, help="Karu full-stack Python web framework CLI.")
@click.version_option(version=__version__, prog_name="karu")
def main() -> None:
    """Root CLI group for Karu commands."""


@main.command("info")
def info_cmd() -> None:
    """Display basic framework information."""
    raise SystemExit(_run_console(["info"]))


@main.command("list")
def list_cmd() -> None:
    """List all registered Karu console commands."""
    raise SystemExit(_run_console(["list"]))


@main.command("help")
@click.argument("command_name", required=False)
def help_cmd(command_name: str | None) -> None:
    """Show available commands or help for a specific command."""
    argv = ["help", command_name] if command_name else ["help"]
    raise SystemExit(_run_console(argv))


@main.command("key:generate")
@click.option("--show", is_flag=True, help="Print the generated key instead of writing .env.")
@click.option(
    "--env-file",
    type=click.Path(dir_okay=False, path_type=str),
    default=None,
    help="Target .env file path.",
)
@click.option("--force", is_flag=True, help="Replace an existing key without asking.")
def key_generate_cmd(show: bool, env_file: str | None, force: bool) -> None:
    """Generate a new 256-bit base64 APP_KEY."""
    argv = ["key:generate"]
    if force:
        argv.append("--force")
    if show:
        argv.append("--show")
    if env_file is not None:
        argv.extend(["--env-file", env_file])
    raise SystemExit(_run_console(argv))


@main.command("docs:search")
@click.argument("query", nargs=-1)
@click.option(
    "--limit",
    type=str,
    default=None,
    help="Maximum number of documentation matches to display.",
)
def docs_search_cmd(query: tuple[str, ...], limit: str | None) -> None:
    """Search bundled Karu documentation by keyword or phrase."""
    argv = ["docs:search"]
    if limit is not None:
        argv.append(f"--limit={limit}")
    if query:
        argv.extend(["--", *query])
    raise SystemExit(_run_console(argv))


@main.command("new")
@click.argument("name")
@click.option(
    "--dir",
    "dest_dir",
    type=click.Path(file_okay=False, path_type=str),
    default=None,
    help="Parent directory in which to create the application.",
)
@click.option("--force", is_flag=True, help="Overwrite files in a non-empty directory.")
@click.option("--api", is_flag=True, help="Scaffold a pure-Python JSON API (no Node/Vite).")
@click.option("--ssr", is_flag=True, help="Scaffold a pure-Python Jinja2 SSR app (no Node/Vite).")
@click.option(
    "--db",
    type=click.Choice(DB_CHOICES),
    default="sqlite",
    show_default=True,
    help="Database driver: picks the karu[...] extra and seeds DB_URL in .env.",
)
@click.option("--redis", is_flag=True, help="Add the karu[redis] extra and REDIS_URL to .env.")
@click.option("--karu-source", default="auto", show_default=True, help=KARU_SOURCE_HELP)
def new_cmd(
    name: str,
    dest_dir: str | None,
    force: bool,
    api: bool,
    ssr: bool,
    db: str,
    redis: bool,
    karu_source: str,
) -> None:
    """Scaffold a new Karu application."""
    argv = ["new", name, f"--db={db}", f"--karu-source={karu_source}"]
    if redis:
        argv.append("--redis")
    if dest_dir is not None:
        argv.append(f"--dir={dest_dir}")
    if force:
        argv.append("--force")
    if api:
        argv.append("--api")
    if ssr:
        argv.append("--ssr")
    raise SystemExit(_run_console(argv))
