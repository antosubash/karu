"""Console command implementing `karu new <name>`."""

from __future__ import annotations

import asyncio
import shlex
import shutil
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


async def _git(git: str, target: Path, *args: str) -> int:
    process = await asyncio.create_subprocess_exec(
        git,
        "-C",
        str(target),
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    return await process.wait()


async def _init_repository(target: Path) -> bool:
    """Run ``git init``, as ``uv init`` does, unless a repository already holds ``target``."""
    git = shutil.which("git")
    if git is None or await _git(git, target, "rev-parse", "--is-inside-work-tree") == 0:
        return False
    return await _git(git, target, "init", "--quiet") == 0


def _first_grants(*, admin: bool, teams: bool) -> list[str]:
    """The commands that let the first person in, after the tables exist."""
    if not admin:
        return []
    # admin:grant makes the account, which teams:grant needs. The role opens the teams' pages.
    steps = ["uv run python main.py admin:grant you@example.com"]
    if teams:
        steps.append("uv run python main.py teams:grant you@example.com operator")
    return steps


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
            ["--jinja", "--ssr", "jinja"],
            is_flag=True,
            help="Scaffold a Jinja2 app, without Node (old name: --ssr).",
        ),
        click.Option(
            ["--auth"],
            is_flag=True,
            help="Add sign-up, login, email verification and password reset pages.",
        ),
        click.Option(
            ["--admin"],
            is_flag=True,
            help="Add the admin panel of karu-contrib[admin], at /admin.",
        ),
        click.Option(
            ["--teams"],
            is_flag=True,
            help="Add teams, invitations and roles of karu-contrib[teams]. Needs --auth.",
        ),
        ValueOption(
            ["--db"],
            type=click.Choice(DB_CHOICES),
            default="sqlite",
            show_default=True,
            help="Database driver: picks the karu[...] extra and seeds DB_URL in .env.",
        ),
        click.Option(
            ["--redis"], is_flag=True, help="Add the karu[redis] extra, and queue jobs in Redis."
        ),
        ValueOption(["--karu-source"], default="auto", show_default=True, help=KARU_SOURCE_HELP),
        click.Option(["--no-git"], is_flag=True, help="Don't start a git repository."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        name, api, jinja = c.params["name"], c.params["api"], c.params["jinja"]
        try:
            source = resolve_karu_source(c.params["karu_source"])
            target = scaffold_app(
                name,
                dest_dir=c.params["dest_dir"],
                force=c.force,
                api=api,
                jinja=jinja,
                auth=c.params["auth"],
                admin=c.params["admin"],
                teams=c.params["teams"],
                karu_source=c.params["karu_source"],
                db=c.params["db"],
                redis=c.params["redis"],
            )
        except (ValueError, FileExistsError, FileNotFoundError) as exc:
            c.error(str(exc))
            return 1

        label = "headless API app" if api else "Jinja2 app" if jinja else "app"
        c.info(f"Created Karu {label} '{name}' at {target}")
        if source is None:
            c.info("karu is installed from PyPI")
        elif "path" in source:
            c.info(f"karu is installed from {source['path']} (editable)")
        else:
            c.info(f"karu is installed from {source['git']}")
        if not c.params["no_git"] and await _init_repository(target):
            c.info("Started a git repository")
        c.echo("")
        c.echo("Next steps:")
        steps = [f"cd {shlex.quote(_display_path(target))}", "uv sync"]
        if not (api or jinja):
            steps.append("pnpm install && pnpm run build")
        if c.params["redis"]:
            steps.append("# Start Redis first, where REDIS_URL in .env points")
        steps += [
            "uv run python main.py migrate",
            *_first_grants(admin=c.params["admin"], teams=c.params["teams"]),
            "uv run python main.py serve",
            *(["uv run python main.py queue:work"] if c.params["redis"] else []),
            "uv run pytest",
        ]
        for step in steps:
            c.echo_raw(f"  {step}")
        c.echo("")
        page = "/docs to see the API's routes" if api else ""
        c.echo(f"While serve runs, open http://localhost:8000{page}.")
        if c.params["teams"]:
            c.echo("")
            c.echo("Users make teams at /teams. The app's README says how to give a team records.")
        return 0
