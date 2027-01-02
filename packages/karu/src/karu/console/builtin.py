"""Built-in console commands (help, list, info, key:generate, route:list, serve, docs:*)."""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import click
from dotenv import dotenv_values

from karu import __version__
from karu._internal.fs import resolve_app_root
from karu._internal.json import encode_json_str
from karu.config.env import is_production_env
from karu.console._click import ValueOption, help_text, unknown_command_message
from karu.console._reload import RELOAD_OPTION
from karu.console._serve import (
    HOST_OPTION,
    GracefulServer,
    build_uvicorn_config,
    serve_until_stopped,
    server_messages,
    shown_host,
    url_host,
)
from karu.console.command import Command, ConsoleContext
from karu.crypt.encrypter import generate_key
from karu.log.scrubber import scrub_url

__all__ = [
    "DocsReadCommand",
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

_APP_KEY_LINE_RE = re.compile(r"^([ \t]*(?:export[ \t]+)?)APP_KEY[ \t]*=.*$", re.MULTILINE)


def write_env_key(env_path: Path, key: str) -> None:
    """Set or append APP_KEY in env_path safely without mutating os.environ."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    line = f"APP_KEY={key}"
    if env_path.is_file():
        content = env_path.read_text(encoding="utf-8")
        # Every line, because the last one is the one that counts.
        updated, found = _APP_KEY_LINE_RE.subn(lambda old: old[1] + line, content)
        if not found:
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
    params = (click.Argument(["command"], required=False),)

    async def handle(self, c: ConsoleContext) -> int:
        target = c.params["command"]
        if target is not None:
            cmd = c.commands.get(target)
            if cmd is None:
                c.error(unknown_command_message(target, c.commands))
                return 1
            c.echo_raw(help_text(cmd))
            return 0
        c.echo(f"Karu {__version__}")
        rows = [(cmd.name, cmd.description) for _, cmd in sorted(c.commands.items())]
        c.table(("Command", "Description"), rows, title="Available Commands")
        return 0


class ListCommand:
    """List all registered console commands."""

    name = "list"
    description = "List all registered commands."

    async def handle(self, c: ConsoleContext) -> int:
        rows = [(cmd.name, cmd.description) for _, cmd in sorted(c.commands.items())]
        c.table(("Command", "Description"), rows, title="Commands")
        return 0


def _probe_paths(app: object) -> tuple[str | None, str | None]:
    routes_opts = getattr(getattr(app, "options", None), "routes", None)
    if routes_opts is None:
        return None, None
    return routes_opts.health, routes_opts.ready


class InfoCommand:
    """Display framework and application summary metadata."""

    name = "info"
    description = "Display framework and application information."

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
            ("Database", scrub_url(cfg.database.url.get_secret_value())),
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
    params = (
        click.Option(
            ["--show"], is_flag=True, help="Print the generated key instead of writing .env."
        ),
        ValueOption(
            ["--env-file"],
            type=click.Path(dir_okay=False, path_type=Path),
            help="Target .env file path.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        key = generate_key()
        if c.params["show"]:
            c.echo(key)
            return 0
        root = c.base_path if c.base_path is not None else resolve_app_root(c.app)
        env_path = c.params["env_file"] or root / ".env"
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
    params = (
        click.Option(["--json"], is_flag=True, help="Print JSON."),
        click.Option(["-v", "--verbose"], is_flag=True, help="Name each route's middleware."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu.routing._table import ROUTE_LIST_KEYS, format_route_list_items

        c.require_app()
        health, ready = _probe_paths(c.app)
        items = sorted(
            format_route_list_items(c.app.route_entries(), health, ready),
            key=lambda row: (row[1], row[0]),
        )
        if c.params["json"]:
            c.echo_raw(
                encode_json_str([dict(zip(ROUTE_LIST_KEYS, row, strict=True)) for row in items])
            )
            return 0
        if c.params["verbose"]:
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
    params = (
        HOST_OPTION,
        ValueOption(["--port"], type=click.IntRange(0, 65535), help="Port (SERVER_PORT)."),
        RELOAD_OPTION,
    )

    async def handle(self, c: ConsoleContext) -> int:
        c.require_app()
        c.app.check_production()  # before Uvicorn, which would exit with its own code
        cfg = c.app.config
        host = c.params["host"] or cfg.server.host
        port = cfg.server.port if c.params["port"] is None else c.params["port"]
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

        say = server_messages(c)

        def listening(bound: int) -> None:
            shown = shown_host(host, cfg.app.url)
            say(f"Listening on http://{shown}:{bound}")
            trusted = urlsplit(cfg.app.url).hostname
            if is_production_env(cfg.app.env) and trusted and shown != url_host(trusted):
                say(f"Requests for hosts other than APP_URL's ({trusted}) are refused.")

        server = GracefulServer(uv_config, on_exit=c.app.stop_event.set, on_listening=listening)
        return await serve_until_stopped(server)


class DocsSearchCommand:
    """Search bundled Karu Markdown documentation from the CLI."""

    name = "docs:search"
    with_startup_hooks = False
    description = "Search bundled Karu documentation by keyword or phrase."
    params = (
        click.Argument(["query"], nargs=-1, required=True),
        ValueOption(
            ["--limit"],
            type=click.IntRange(min=1),
            default=10,
            show_default=True,
            help="Maximum number of matches to show.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu.docs import search_docs

        query = " ".join(c.params["query"]).strip()
        hits = search_docs(query, limit=c.params["limit"])
        if not hits:
            c.info(f"No documentation matches for {query!r}.")
            return 0

        for hit in hits:
            heading_part = f" [{hit.heading}]" if hit.heading else ""
            c.echo(f"{hit.doc}:{hit.line_number}{heading_part} — {hit.snippet}")
        return 0


class DocsReadCommand:
    """Read a bundled Karu or add-on Markdown guide from the CLI."""

    name = "docs:read"
    with_startup_hooks = False
    description = "Read a bundled Karu or add-on documentation guide."
    params = (
        click.Argument(["doc"], required=True),
        ValueOption(
            ["--section"],
            default=None,
            help="Filter output to matching Markdown heading section(s).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu.docs import extract_doc_sections, list_docs, read_doc

        doc = str(c.params["doc"])
        try:
            content = read_doc(doc)
        except (FileNotFoundError, ValueError) as exc:
            available = list_docs()
            matches = difflib.get_close_matches(doc, available, n=5, cutoff=0.4)
            if not matches and not doc.endswith(".md"):
                matches = difflib.get_close_matches(f"{doc}.md", available, n=5, cutoff=0.4)
            c.error(str(exc))
            if matches:
                c.echo(f"Did you mean: {', '.join(matches)}")
            if available:
                c.echo(f"Available docs: {', '.join(available)}")
            return 1

        section = c.params["section"]
        if section is not None:
            sections, headings = extract_doc_sections(content, str(section))
            if not sections:
                c.error(f"No section matching {section!r} in {doc}.")
                if headings:
                    c.echo("Available headings:")
                    for heading in headings:
                        c.echo(f"  {heading}")
                return 1
            c.echo_raw("\n\n".join(sections))
            return 0

        c.echo_raw(content.rstrip("\n"))
        return 0


def standalone_commands() -> tuple[Command, ...]:
    """Return built-in commands that execute without an App instance."""
    from karu.scaffold.commands import NewCommand
    from karu.scaffold.guides import AgentsUpdateCommand

    return (
        HelpCommand(),
        ListCommand(),
        InfoCommand(),
        KeyGenerateCommand(),
        DocsSearchCommand(),
        DocsReadCommand(),
        NewCommand(),
        AgentsUpdateCommand(),
    )


def default_commands() -> tuple[Command, ...]:
    """Return built-in Karu commands (skipping DB/AI commands when extras are absent)."""
    import importlib.util

    from karu.cache.commands import CacheClearCommand, CachePruneCommand
    from karu.event.commands import EventListCommand
    from karu.feature.commands import (
        FeatureOverrideCommand,
        FeaturePurgeCommand,
        FeatureResetCommand,
    )
    from karu.i18n.commands import I18nCheckCommand, I18nExtractCommand
    from karu.openapi.commands import OpenAPIExportCommand
    from karu.queue._make_job import MakeJobCommand
    from karu.queue.commands import (
        QueueClearCommand,
        QueueFailedCommand,
        QueueFlushCommand,
        QueueForgetCommand,
        QueueRetryCommand,
        QueueShowCommand,
        QueueStatusCommand,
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
    from karu.settings.commands import (
        SettingsListCommand,
        SettingsResetCommand,
        SettingsSetCommand,
    )
    from karu.verify.command import VerifyCommand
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
        VerifyCommand(),
        ServeCommand(),
        ReverbStartCommand(),
        VendorPublishCommand(),
        EventListCommand(),
        QueueWorkCommand(),
        QueueStatusCommand(),
        QueueFailedCommand(),
        QueueShowCommand(),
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
        FeatureOverrideCommand(),
        FeatureResetCommand(),
        SettingsListCommand(),
        SettingsSetCommand(),
        SettingsResetCommand(),
        I18nCheckCommand(),
        I18nExtractCommand(),
        SearchImportCommand(),
        SearchFlushCommand(),
        SearchStatusCommand(),
        WorkflowListCommand(),
        WorkflowInspectCommand(),
        WorkflowCancelCommand(),
        WorkflowRetryCommand(),
        WorkflowRecoverCommand(),
        WorkflowPruneCommand(),
        *make_commands(),
    ]
    if importlib.util.find_spec("pydantic_ai") is not None:
        from karu.ai.commands import AIPruneCommand

        cmds.append(AIPruneCommand())
    if importlib.util.find_spec("sqlalchemy") is not None:
        from karu.auth.token_commands import (
            TokenCreateCommand,
            TokenListCommand,
            TokenPruneCommand,
            TokenRevokeCommand,
        )
        from karu.migrate.commands import (
            MigrateCheckCommand,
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
                MigrateCheckCommand(),
                MigrateStatusCommand(),
                SchemaDumpCommand(),
                DbSeedCommand(),
                TokenCreateCommand(),
                TokenListCommand(),
                TokenRevokeCommand(),
                TokenPruneCommand(),
            )
        )
    return tuple(cmds)
