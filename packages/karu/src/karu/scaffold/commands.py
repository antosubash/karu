"""Console command implementing `karu new <name>`."""

from __future__ import annotations

import shlex
from pathlib import Path

import click

from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.scaffold._common import DB_CHOICES
from karu.scaffold.generator import scaffold_app
from karu.scaffold.source import KARU_SOURCE_HELP, resolve_karu_source

__all__ = ["NewCommand"]


def _display_path(target: Path) -> str:
    """Path relative to the current directory when the app was created below it."""
    try:
        rel = target.relative_to(Path.cwd().resolve())
    except ValueError:
        return str(target)
    return str(rel) if str(rel) != "." else str(target)


class NewCommand:
    """Scaffold a new Karu application directory from the bundled starter template."""

    name = "new"
    description = "Create a new Karu application."
    params = (
        click.Argument(["name"]),
        ValueOption(
            ["--dir", "dest_dir"],
            type=click.Path(file_okay=False, path_type=Path),
            help="Parent directory in which to create the application.",
        ),
        click.Option(
            ["--api"], is_flag=True, help="Scaffold a pure-Python JSON API (no Node/Vite)."
        ),
        click.Option(
            ["--ssr"], is_flag=True, help="Scaffold a pure-Python Jinja2 SSR app (no Node/Vite)."
        ),
        ValueOption(
            ["--db"],
            type=click.Choice(DB_CHOICES),
            default="sqlite",
            show_default=True,
            help="Database driver: picks the karu[...] extra and seeds DB_URL in .env.",
        ),
        click.Option(
            ["--redis"], is_flag=True, help="Add the karu[redis] extra and REDIS_URL to .env."
        ),
        ValueOption(["--karu-source"], default="auto", show_default=True, help=KARU_SOURCE_HELP),
    )

    async def handle(self, c: ConsoleContext) -> int:
        name, api, ssr = c.params["name"], c.params["api"], c.params["ssr"]
        try:
            source = resolve_karu_source(c.params["karu_source"])
            target = scaffold_app(
                name,
                dest_dir=c.params["dest_dir"],
                force=c.force,
                api=api,
                ssr=ssr,
                karu_source=c.params["karu_source"],
                db=c.params["db"],
                redis=c.params["redis"],
            )
        except (ValueError, FileExistsError, FileNotFoundError) as exc:
            c.error(str(exc))
            return 1

        label = "headless API app" if api else "Jinja2 SSR app" if ssr else "app"
        c.info(f"Created Karu {label} '{name}' at {target}")
        if source is None:
            c.info("karu is installed from PyPI")
        elif "path" in source:
            c.info(f"karu is installed from {source['path']} (editable)")
        else:
            c.info(f"karu is installed from {source['git']}")
        c.echo("")
        c.echo("Next steps:")
        steps = [f"cd {shlex.quote(_display_path(target))}", "uv sync"]
        if not (api or ssr):
            steps.append("pnpm install && pnpm run build")
        steps += [
            "uv run python main.py migrate",
            "uv run python main.py serve",
            "uv run pytest",
        ]
        for step in steps:
            c.echo_raw(f"  {step}")
        return 0
