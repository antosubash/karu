"""Built-in Karu console commands (help, list, info, key:generate, route:list, serve)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import uvicorn

from karu import __version__
from karu._internal.json import encode_json_str
from karu.console.command import Command, ConsoleContext
from karu.crypt.encrypter import generate_key

__all__ = [
    "HelpCommand",
    "InfoCommand",
    "KeyGenerateCommand",
    "ListCommand",
    "RouteListCommand",
    "ServeCommand",
    "default_commands",
    "standalone_commands",
    "write_env_key",
]

_APP_KEY_LINE_RE = re.compile(r"^APP_KEY=.*$", re.MULTILINE)


def _flag_value(args: tuple[str, ...], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, arg in enumerate(args):
        if arg == flag and idx + 1 < len(args):
            return args[idx + 1]
        if arg.startswith(prefix):
            return arg[len(prefix) :]
    return None


def write_env_key(env_path: Path, key: str) -> None:
    """Set or append APP_KEY in env_path safely without mutating os.environ."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    line = f"APP_KEY={key}"
    if env_path.is_file():
        content = env_path.read_text(encoding="utf-8")
        if _APP_KEY_LINE_RE.search(content):
            updated = _APP_KEY_LINE_RE.sub(lambda _: line, content, count=1)
        else:
            sep = "" if not content or content.endswith("\n") else "\n"
            updated = f"{content}{sep}{line}\n"
        env_path.write_text(updated, encoding="utf-8")
        return

    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


class HelpCommand:
    """Display usage summary for all commands or a specific named command."""

    name = "help"
    description = "Show available commands or help for a specific command."
    usage = "help [command]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.args:
            target = c.args[0]
            cmd = c.commands.get(target)
            if cmd is None:
                c.error(f"Unknown command: {target}")
                return 1
            c.echo(f"{cmd.name} — {cmd.description}")
            usage = getattr(cmd, "usage", None)
            if isinstance(usage, str) and usage:
                c.echo(f"Usage: {usage}")
            elif usage:
                for line in usage:
                    c.echo(f"Usage: {line}")
            return 0
        c.echo(f"Karu {__version__}")
        rows = [(cmd.name, cmd.description) for _, cmd in sorted(c.commands.items())]
        c.table(("Command", "Description"), rows, title="Available Commands")
        return 0


class ListCommand:
    """List all registered console commands."""

    name = "list"
    description = "List all registered commands."
    usage = "list"

    async def handle(self, c: ConsoleContext) -> int:
        rows = [(cmd.name, cmd.description) for _, cmd in sorted(c.commands.items())]
        c.table(("Command", "Description"), rows, title="Commands")
        return 0


class InfoCommand:
    """Display framework and application summary metadata."""

    name = "info"
    description = "Display framework and application information."
    usage = "info"

    async def handle(self, c: ConsoleContext) -> int:
        c.echo(f"karu {__version__}")
        if c.app is None:
            return 0
        cfg = c.app.config
        entries = c.app.route_entries()
        health = getattr(getattr(getattr(c.app, "options", None), "routes", None), "health", None)
        routes_label = f"{len(entries)} (+1 {health})" if health else str(len(entries))
        rows = [
            ("App Name", str(cfg.app.name)),
            ("Environment", str(cfg.app.env)),
            ("Debug", str(cfg.app.debug)),
            ("URL", str(cfg.app.url)),
            ("Routes", routes_label),
        ]
        c.table(("Setting", "Value"), rows, title="Application Info")
        return 0


class KeyGenerateCommand:
    """Generate a new 256-bit base64 APP_KEY and print or persist it in .env."""

    name = "key:generate"
    description = "Generate a new 256-bit base64 APP_KEY."
    usage = "key:generate [--show] [--env-file=<path>]"

    async def handle(self, c: ConsoleContext) -> int:
        key = generate_key()
        if c.options.get("show") or "--show" in c.args:
            c.echo(key)
            return 0
        env_file_arg = _flag_value(c.args, "--env-file") or c.options.get("env_file")
        if env_file_arg:
            env_path = Path(str(env_file_arg))
        else:
            root = getattr(getattr(c.app, "env", None), "root", None)
            base_dir = Path(root) if root is not None else Path.cwd()
            env_path = base_dir / ".env"
        write_env_key(env_path, key)
        c.info(f"Application key set in {env_path}")
        return 0


class RouteListCommand:
    """Print the compiled route table for the current application."""

    name = "route:list"
    description = "List all registered HTTP routes."
    usage = "route:list [--json]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("route:list requires an application instance.")
            return 1
        entries = c.app.route_entries()
        items = [
            (
                "|".join(e.methods), e.uri, e.name or "-",
                e.domain or "-", e.stack, int(e.middleware_count),
            )
            for e in entries
        ]  # fmt: skip
        health_path = getattr(getattr(c.app, "options", None), "routes", None)
        if health_path is not None and health_path.health:
            items.append(("GET|HEAD", health_path.health, "health", "-", "bare", 0))
        if c.options.get("json") or "--json" in c.args:
            keys = ("methods", "uri", "name", "domain", "stack", "middleware_count")
            c.echo_raw(encode_json_str([dict(zip(keys, row, strict=True)) for row in items]))
            return 0
        rows = [(*row[:-1], str(row[-1])) for row in items]
        c.table(
            ("Methods", "URI", "Name", "Domain", "Stack", "MW"), rows,
            title="Registered Routes",
            no_wrap_columns=("Methods", "URI", "Name", "Stack", "MW"),
        )  # fmt: skip
        return 0


class ServeCommand:
    """Serve the Karu ASGI application using Uvicorn with proxy_headers=False."""

    name = "serve"
    description = "Run the HTTP application with Uvicorn."
    usage = "serve [--host=127.0.0.1] [--port=8000]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("serve requires an application instance.")
            return 1
        cfg = c.app.config
        host = _flag_value(c.args, "--host") or cfg.server.host
        port_raw = _flag_value(c.args, "--port")
        if port_raw is not None:
            try:
                port = int(port_raw)
            except ValueError:
                c.error(f"Invalid port: {port_raw!r}")
                return 1
        else:
            port = cfg.server.port
        uv_config = uvicorn.Config(
            c.app,
            host=host,
            port=port,
            proxy_headers=False,
            lifespan="on",
            log_config=None,
        )
        server = uvicorn.Server(uv_config)
        display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        c.info(f"Listening on http://{display_host}:{port}")
        await server.serve()
        return 0


def standalone_commands() -> tuple[Command, ...]:
    """Return built-in commands that execute without an App instance."""
    from karu.scaffold.commands import NewCommand

    return (
        HelpCommand(),
        ListCommand(),
        InfoCommand(),
        KeyGenerateCommand(),
        NewCommand(),
    )


def default_commands() -> tuple[Command, ...]:
    """Return all built-in Karu console commands (skipping DB commands if sqlalchemy is absent)."""
    import importlib.util

    from karu.event.commands import EventListCommand
    from karu.queue.commands import (
        MakeJobCommand,
        QueueClearCommand,
        QueueFailedCommand,
        QueueFlushCommand,
        QueueForgetCommand,
        QueueRetryCommand,
        QueueWorkCommand,
    )
    from karu.schedule.commands import (
        ScheduleListCommand,
        ScheduleRunCommand,
        ScheduleWorkCommand,
    )
    from karu.view.commands import VendorPublishCommand

    cmds: list[Command] = [
        *standalone_commands(),
        RouteListCommand(),
        ServeCommand(),
        VendorPublishCommand(),
        EventListCommand(),
        QueueWorkCommand(),
        QueueFailedCommand(),
        QueueRetryCommand(),
        QueueForgetCommand(),
        QueueFlushCommand(),
        QueueClearCommand(),
        MakeJobCommand(),
        ScheduleRunCommand(),
        ScheduleWorkCommand(),
        ScheduleListCommand(),
    ]
    if importlib.util.find_spec("sqlalchemy") is not None:
        from karu.cache.commands import CacheClearCommand, CachePruneCommand
        from karu.migrate.commands import (
            MakeMigrationCommand,
            MigrateCommand,
            MigrateFreshCommand,
            MigrateStatusCommand,
            SchemaDumpCommand,
        )
        from karu.seed.commands import DbSeedCommand

        cmds.extend(
            (
                MigrateCommand(),
                MigrateFreshCommand(),
                MigrateStatusCommand(),
                MakeMigrationCommand(),
                SchemaDumpCommand(),
                DbSeedCommand(),
                CacheClearCommand(),
                CachePruneCommand(),
            )
        )
    return tuple(cmds)
