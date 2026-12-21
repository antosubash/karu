"""Console command implementing `karu new <name>`."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from karu.console._args import flag_value, positional_args
from karu.console.command import ConsoleContext
from karu.scaffold.generator import scaffold_app
from karu.scaffold.source import resolve_karu_source

__all__ = ["NewCommand"]

_USAGE = (
    "new <name> [--dir=<parent>] [--force] [--api | --ssr] [--db=sqlite|postgres] [--redis] "
    "[--karu-source=auto|pypi|<path>|git+<url>[@<rev>]]"
)
_VALUE_FLAGS = ("--dir", "--db", "--karu-source")


@dataclass(slots=True)
class _NewArgs:
    name: str | None
    dest_dir: Path | None
    force: bool
    api: bool
    ssr: bool
    db: str
    redis: bool
    karu_source: str


def _option(c: ConsoleContext, flag: str) -> str | None:
    raw = flag_value(c.args, flag)
    if raw is None:
        opt = c.options.get(flag.lstrip("-"))
        raw = opt if isinstance(opt, str) else None
    return raw


def _parse(c: ConsoleContext) -> _NewArgs:
    positional = positional_args(c.args, value_flags=_VALUE_FLAGS)
    raw_name = positional[0] if positional else c.options.get("name")
    dest = _option(c, "--dir")
    return _NewArgs(
        name=str(raw_name) if raw_name else None,
        dest_dir=Path(dest) if dest else None,
        force=bool(c.force or c.options.get("force")),
        api=bool(c.options.get("api")),
        ssr=bool(c.options.get("ssr")),
        db=_option(c, "--db") or "sqlite",
        redis=bool(c.options.get("redis")),
        karu_source=_option(c, "--karu-source") or "auto",
    )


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
    usage = _USAGE

    async def handle(self, c: ConsoleContext) -> int:
        args = _parse(c)
        if not args.name:
            c.error(f"Usage: karu {_USAGE}")
            return 1
        try:
            source = resolve_karu_source(args.karu_source)
            target = scaffold_app(
                args.name,
                dest_dir=args.dest_dir,
                force=args.force,
                api=args.api,
                ssr=args.ssr,
                karu_source=args.karu_source,
                db=args.db,
                redis=args.redis,
            )
        except (ValueError, FileExistsError, FileNotFoundError) as exc:
            c.error(str(exc))
            return 1

        label = "headless API app" if args.api else "Jinja2 SSR app" if args.ssr else "app"
        c.info(f"Created Karu {label} '{args.name}' at {target}")
        if source is None:
            c.warning(
                "karu is installed from PyPI in this app, but no release is published yet: "
                "'uv sync' will fail. Re-run with --karu-source=<path to a karu checkout> "
                "or --karu-source=git+<url>."
            )
        elif "path" in source:
            c.info(f"karu is installed from {source['path']} (editable)")
        else:
            c.info(f"karu is installed from {source['git']}")
        c.echo("")
        c.echo("Next steps:")
        steps = [f"cd {shlex.quote(_display_path(target))}", "uv sync"]
        if not (args.api or args.ssr):
            steps.append("pnpm install && pnpm run build")
        steps += [
            "uv run python main.py migrate",
            "uv run python main.py serve",
            "uv run pytest",
        ]
        for step in steps:
            c.echo_raw(f"  {step}")
        return 0
