"""Console command implementing `karu new <name>`."""

from __future__ import annotations

import shlex
from pathlib import Path

from karu.console.command import ConsoleContext
from karu.scaffold.generator import scaffold_app

__all__ = ["NewCommand"]


def _parse_args(args: tuple[str, ...]) -> tuple[str | None, Path | None, bool, bool, bool]:
    app_name: str | None = None
    dest_dir: Path | None = None
    force = False
    api = False
    ssr = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--force":
            force = True
        elif arg == "--api":
            api = True
        elif arg == "--ssr":
            ssr = True
        elif arg == "--dir" and idx + 1 < len(args):
            dest_dir = Path(args[idx + 1])
            idx += 1
        elif arg.startswith("--dir="):
            dest_dir = Path(arg[len("--dir=") :])
        elif not arg.startswith("-") and app_name is None:
            app_name = arg
        idx += 1
    return app_name, dest_dir, force, api, ssr


class NewCommand:
    """Scaffold a new Karu application directory from the bundled starter template."""

    name = "new"
    description = "Create a new Karu application."
    usage = "new <name> [--dir=<parent>] [--force] [--api | --ssr]"

    async def handle(self, c: ConsoleContext) -> int:
        app_name, dest_dir, force, api, ssr = _parse_args(c.args)
        if not app_name:
            raw_opt = c.options.get("name")
            app_name = str(raw_opt) if raw_opt else None
        if dest_dir is None and c.options.get("dir"):
            dest_dir = Path(str(c.options["dir"]))
        force = force or bool(c.force) or bool(c.options.get("force", False))
        api = api or bool(c.options.get("api", False))
        ssr = ssr or bool(c.options.get("ssr", False))

        if not app_name:
            c.error("Usage: karu new <name> [--dir=<parent>] [--force] [--api | --ssr]")
            return 1

        try:
            if api and ssr:
                raise ValueError("Cannot combine --api and --ssr.")
            if api:
                target = scaffold_app(app_name, dest_dir=dest_dir, force=force, api=True)
            elif ssr:
                target = scaffold_app(app_name, dest_dir=dest_dir, force=force, ssr=True)
            else:
                target = scaffold_app(app_name, dest_dir=dest_dir, force=force)
        except (ValueError, FileExistsError, FileNotFoundError) as exc:
            c.error(str(exc))
            return 1

        label = "headless API app" if api else "Jinja2 SSR app" if ssr else "app"
        c.info(f"Created Karu {label} '{app_name}' at {target}")
        c.echo("")
        c.echo("Next steps:")
        cd_target = str(target) if dest_dir is not None else app_name
        c.echo_raw(f"  cd {shlex.quote(cd_target)}")
        c.echo("  uv sync")
        if not (api or ssr):
            c.echo("  pnpm install && pnpm run build")
        c.echo("  uv run python main.py serve")
        return 0
