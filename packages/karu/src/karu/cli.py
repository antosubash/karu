"""Command-line entrypoint for Karu."""

from __future__ import annotations

import asyncio
import sys

import click
from rich.console import Console as RichConsole

from karu import __version__
from karu.console.builtin import standalone_commands
from karu.console.runner import Console


def _run_console(argv: list[str]) -> int:
    rich_console = RichConsole(
        file=sys.stdout,
        force_terminal=False,
        no_color=True,
    )
    runner = Console(console=rich_console, defaults=standalone_commands())
    return asyncio.run(runner.arun(argv))


@click.group(help="Karu full-stack Python web framework CLI.")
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
def key_generate_cmd(show: bool, env_file: str | None) -> None:
    """Generate a new 256-bit base64 APP_KEY."""
    argv = ["key:generate"]
    if show:
        argv.append("--show")
    if env_file is not None:
        argv.extend(["--env-file", env_file])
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
def new_cmd(name: str, dest_dir: str | None, force: bool, api: bool, ssr: bool) -> None:
    """Scaffold a new Karu application."""
    argv = ["new", name]
    if dest_dir is not None:
        argv.append(f"--dir={dest_dir}")
    if force:
        argv.append("--force")
    if api:
        argv.append("--api")
    if ssr:
        argv.append("--ssr")
    raise SystemExit(_run_console(argv))
