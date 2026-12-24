"""Built-in console commands (help, list, info, key:generate, route:list, serve, docs:search)."""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values

from karu import __version__
from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu.config.env import is_production_env
from karu.console._args import flag_value, has_flag, positional_args
from karu.console._serve import GracefulServer, build_uvicorn_config
from karu.console._validate import unknown_command_message
from karu.console.command import Command, ConsoleContext
from karu.crypt.encrypter import generate_key
from karu.log.scrubber import REDACTED, scrub_value

__all__ = [
    "DocsSearchCommand",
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

_DB_PASSWORD_RE = re.compile(r"(://[^:@/]*):.*@")
_APP_KEY_LINE_RE = re.compile(r"^APP_KEY=.*$", re.MULTILINE)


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
                c.error(unknown_command_message(target, c.commands))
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


def _probe_paths(app: object) -> tuple[str | None, str | None]:
    routes_opts = getattr(getattr(app, "options", None), "routes", None)
    if routes_opts is None:
        return None, None
    return routes_opts.health, routes_opts.ready


def _shown_db_url(url: str) -> str:
    """The URL without its password, even one with characters that should be escaped."""
    return str(scrub_value(_DB_PASSWORD_RE.sub(rf"\1:{REDACTED}@", url)))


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
        health, ready = _probe_paths(c.app)
        extras = [f"+1 {p}" for p in (health, ready) if p]
        routes_label = f"{len(entries)} ({', '.join(extras)})" if extras else str(len(entries))
        dotenv = getattr(getattr(c.app, "env", None), "dotenv_path", None)
        rows = [
            ("App Name", str(cfg.app.name)),
            ("Environment", str(cfg.app.env)),
            ("Debug", str(cfg.app.debug)),
            ("URL", str(cfg.app.url)),
            ("Env File", str(dotenv) if dotenv is not None else "(none loaded)"),
            ("Database", _shown_db_url(cfg.database.url.get_secret_value())),
            ("Cache", str(cfg.cache.driver)),
            ("Queue", str(cfg.queue.driver)),
            ("Session", str(cfg.session.driver)),
            ("Routes", routes_label),
        ]
        c.table(("Setting", "Value"), rows, title="Application Info", no_wrap_columns=("Value",))
        return 0


class KeyGenerateCommand:
    """Generate a new 256-bit base64 APP_KEY and print or persist it in .env."""

    name = "key:generate"
    description = "Generate a new 256-bit base64 APP_KEY."
    usage = "key:generate [--show] [--env-file=<path>] [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        key = generate_key()
        if c.options.get("show") or has_flag(c.args, "--show"):
            c.echo(key)
            return 0
        env_file_arg = flag_value(c.args, "--env-file") or c.options.get("env_file")
        env_path = Path(str(env_file_arg)) if env_file_arg else resolve_app_root(c.app) / ".env"
        current = dotenv_values(env_path) if env_path.is_file() else {}
        # The key belongs to the file's environment, which may not be the one of this process.
        known = [current.get("APP_ENV"), os.environ.get("APP_ENV")]
        if c.app is not None:
            known.append(c.env_name)
        names = [name for name in known if name]
        c.env_name = next(filter(is_production_env, names), names[0] if names else c.env_name)
        if current.get("APP_KEY"):
            proceed = c.confirm_to_proceed(
                f"{env_path} already has an APP_KEY. Data and sessions encrypted with it can't "
                "be read again unless you move it to APP_PREVIOUS_KEYS. Replace it?"
            )
            if not proceed:
                return 1
        write_env_key(env_path, key)
        c.info(f"Application key set in {env_path}")
        return 0


class RouteListCommand:
    """Print the compiled route table for the current application."""

    name = "route:list"
    with_startup_hooks = False
    description = "List all registered HTTP routes."
    usage = "route:list [--json] [-v|--verbose]"

    async def handle(self, c: ConsoleContext) -> int:
        from karu.routing._table import ROUTE_LIST_KEYS, format_route_list_items

        if c.app is None:
            c.error("route:list requires an application instance.")
            return 1
        health, ready = _probe_paths(c.app)
        items = format_route_list_items(c.app.route_entries(), health, ready)
        if c.options.get("json") or has_flag(c.args, "--json"):
            c.echo_raw(
                encode_json_str([dict(zip(ROUTE_LIST_KEYS, row, strict=True)) for row in items])
            )
            return 0
        if has_flag(c.args, "-v") or has_flag(c.args, "--verbose"):
            rows = [(*row[:5], ", ".join(row[8]) or "-") for row in items]
            last = "Middleware"
        else:
            rows = [(*row[:5], str(row[5])) for row in items]
            last = "MW"
        c.table(
            ("Methods", "URI", "Name", "Domain", "Stack", last), rows,
            title="Registered Routes",
            no_wrap_columns=("Methods", "URI", "Name", "Stack", "MW"),
        )  # fmt: skip
        return 0


class ServeCommand:
    """Serve the Karu ASGI application using Uvicorn with proxy_headers=False."""

    name = "serve"
    manages_lifespan = True
    description = "Run the HTTP application with Uvicorn (defaults: SERVER_HOST/SERVER_PORT)."
    usage = "serve [--host=<host>] [--port=<port>]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("serve requires an application instance.")
            return 1
        cfg = c.app.config
        host = flag_value(c.args, "--host") or cfg.server.host
        port_raw = flag_value(c.args, "--port")
        if port_raw is not None:
            try:
                port = int(port_raw)
            except ValueError:
                c.error(f"Invalid port: {port_raw!r}")
                return 1
        else:
            port = cfg.server.port
        uv_config = build_uvicorn_config(
            c.app,
            host=host,
            port=port,
            shutdown_timeout=cfg.server.shutdown_timeout,
        )
        if cfg.server.workers > 1:
            c.warning(
                f"SERVER_WORKERS={cfg.server.workers} is ignored by in-process 'serve' "
                "(runs a single worker). For several, run 'uvicorn app.bootstrap:create_app "
                f"--factory --no-proxy-headers --no-access-log --workers {cfg.server.workers} "
                f"--host {host} --port {port} --timeout-graceful-shutdown "
                f"{uv_config.timeout_graceful_shutdown}'."
            )
        server = GracefulServer(uv_config)
        if hasattr(server, "on_exit"):
            server.on_exit = c.app.stop_event.set
        display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        c.info(f"Listening on http://{display_host}:{port}")
        await server.serve()
        return 0


class DocsSearchCommand:
    """Search bundled Karu Markdown documentation from the CLI."""

    name = "docs:search"
    with_startup_hooks = False
    description = "Search bundled Karu documentation by keyword or phrase."
    usage = "docs:search <query> [--limit=<n>]"

    async def handle(self, c: ConsoleContext) -> int:
        from karu.docs import search_docs

        limit = 10
        raw_limit = flag_value(c.args, "--limit")
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except ValueError:
                c.error(f"Invalid --limit value: {raw_limit!r}")
                return 1
            if limit <= 0:
                c.error("--limit must be a positive integer.")
                return 1

        terms = positional_args(c.args, value_flags=("--limit",))
        query = " ".join(terms).strip()
        if not query:
            c.error(f"Usage: {self.usage}")
            return 1

        hits = search_docs(query, limit=limit)
        if not hits:
            c.info(f"No documentation matches for {query!r}.")
            return 0

        for hit in hits:
            heading_part = f" [{hit.heading}]" if hit.heading else ""
            c.echo(f"{hit.doc}:{hit.line_number}{heading_part} — {hit.snippet}")
        return 0


def standalone_commands() -> tuple[Command, ...]:
    """Return built-in commands that execute without an App instance."""
    from karu.scaffold.commands import NewCommand

    return (
        HelpCommand(),
        ListCommand(),
        InfoCommand(),
        KeyGenerateCommand(),
        DocsSearchCommand(),
        NewCommand(),
    )


def default_commands() -> tuple[Command, ...]:
    """Return all built-in Karu console commands (skipping DB commands if sqlalchemy is absent)."""
    import importlib.util

    from karu.ai.commands import AIPruneCommand
    from karu.cache.commands import CacheClearCommand, CachePruneCommand
    from karu.event.commands import EventListCommand
    from karu.feature.commands import FeaturePurgeCommand
    from karu.openapi.commands import OpenAPIExportCommand
    from karu.queue.commands import (
        MakeJobCommand,
        QueueClearCommand,
        QueueFailedCommand,
        QueueFlushCommand,
        QueueForgetCommand,
        QueueRetryCommand,
        QueueWorkCommand,
    )
    from karu.reverb.commands import ReverbStartCommand
    from karu.scaffold.make import make_commands
    from karu.schedule.commands import (
        ScheduleListCommand,
        ScheduleRunCommand,
        ScheduleWorkCommand,
    )
    from karu.search.commands import (
        SearchFlushCommand,
        SearchImportCommand,
        SearchStatusCommand,
    )
    from karu.view.commands import VendorPublishCommand
    from karu.workflow.commands import (
        WorkflowCancelCommand,
        WorkflowInspectCommand,
        WorkflowListCommand,
        WorkflowPruneCommand,
        WorkflowRecoverCommand,
        WorkflowRetryCommand,
    )

    cmds: list[Command] = [
        *standalone_commands(),
        RouteListCommand(),
        OpenAPIExportCommand(),
        ServeCommand(),
        ReverbStartCommand(),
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
        CacheClearCommand(),
        CachePruneCommand(),
        FeaturePurgeCommand(),
        SearchImportCommand(),
        SearchFlushCommand(),
        SearchStatusCommand(),
        WorkflowListCommand(),
        WorkflowInspectCommand(),
        WorkflowCancelCommand(),
        WorkflowRetryCommand(),
        WorkflowRecoverCommand(),
        WorkflowPruneCommand(),
        AIPruneCommand(),
        *make_commands(),
    ]
    if importlib.util.find_spec("sqlalchemy") is not None:
        from karu.migrate.commands import (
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
                SchemaDumpCommand(),
                DbSeedCommand(),
            )
        )
    return tuple(cmds)
