"""Console command implementing `karu new <name>`."""

from __future__ import annotations

from pathlib import Path

from karu.console.command import ConsoleContext
from karu.scaffold.generator import scaffold_app

__all__ = ["NewCommand"]


def _parse_args(args: tuple[str, ...]) -> tuple[str | None, Path | None, bool]:
    app_name: str | None = None
    dest_dir: Path | None = None
    force = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--force":
            force = True
        elif arg == "--dir" and idx + 1 < len(args):
            dest_dir = Path(args[idx + 1])
            idx += 1
        elif arg.startswith("--dir="):
            dest_dir = Path(arg[len("--dir=") :])
        elif not arg.startswith("-") and app_name is None:
            app_name = arg
        idx += 1
    return app_name, dest_dir, force


class NewCommand:
    """Scaffold a new Karu application directory from the bundled starter template."""

    name = "new"
    description = "Create a new Karu application."
    usage = "new <name> [--dir=<parent>] [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        app_name, dest_dir, force = _parse_args(c.args)
        if not app_name:
            raw_opt = c.options.get("name")
            app_name = str(raw_opt) if raw_opt else None
        if dest_dir is None and c.options.get("dir"):
            dest_dir = Path(str(c.options["dir"]))
        force = force or bool(c.force) or bool(c.options.get("force", False))

        if not app_name:
            c.error("Usage: karu new <name> [--dir=<parent>] [--force]")
            return 1

        try:
            target = scaffold_app(app_name, dest_dir=dest_dir, force=force)
        except (ValueError, FileExistsError, FileNotFoundError) as exc:
            c.error(str(exc))
            return 1

        c.info(f"Created Karu app '{app_name}' at {target}")
        c.echo("")
        c.echo("Next steps:")
        c.echo(f"  cd {app_name}")
        c.echo("  uv sync")
        c.echo("  pnpm install && pnpm run build")
        c.echo("  uv run python main.py serve")
        return 0
