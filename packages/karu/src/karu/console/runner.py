"""Console command registry and async/sync dispatcher for Karu."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import click
from rich.console import Console as RichConsole

from karu import __version__
from karu._internal.scope import enter_unit, get_attr_without_masking
from karu.console._click import check_params, parse, split_params, unknown_command_message
from karu.console._failures import service_failure
from karu.console._reload import reload_wanted, run_reloading
from karu.console.builtin import default_commands, standalone_commands
from karu.console.command import Command, ConsoleContext, InputFn, Isolation, SearchFn

__all__ = ["Console"]

_DEFAULT_ISOLATION_TTL = 3600.0
_HELP_FLAGS = frozenset({"-h", "--help"})


def _wants_ticks(command: Command, ctx: ConsoleContext) -> bool:
    """Whether the command opted into ticks (`with_ticks` bool or `(ctx) -> bool`)."""
    flag = getattr(command, "with_ticks", False)
    return bool(flag(ctx)) if callable(flag) else bool(flag)


def _tick_process(command: Command) -> str:
    """Process kind used for ``Tick.processes`` placement (``tick_process`` or command name)."""
    declared = getattr(command, "tick_process", None)
    return str(declared) if declared else str(command.name)


def _wants_startup_hooks(command: Command, ctx: ConsoleContext) -> bool:
    """Whether ``Registrar.on_startup`` hooks run: ``with_startup_hooks`` (bool or
    ``(ctx) -> bool``) if the command declares it, else yes. Schema/introspection built-ins
    (``migrate*``, ``route:list``, ...) opt out so hooks may rely on migrated tables."""
    flag = getattr(command, "with_startup_hooks", True)
    return bool(flag(ctx)) if callable(flag) else bool(flag)


def _is_missing_extra_error(exc: RuntimeError | ImportError) -> bool:
    msg = str(exc)
    lower = msg.lower()
    return "karu[" in msg and ("install" in lower or "requires" in lower or "required" in lower)


def _report_failure(command: Command, ctx: ConsoleContext, exc: Exception) -> bool:
    """Print a known database or connection failure in a few lines; ``False`` for any other."""
    options = getattr(ctx.app, "options", None)
    secret_keys = getattr(options, "log_secret_keys", ())
    failure = service_failure(command.name, exc, secret_keys=secret_keys)
    if failure is None:
        return False
    ctx.error(f"{command.name} failed. {failure}")
    # A worker that dies on a server leaves its traceback in the app's log.
    logger = getattr(ctx.app, "logger", None)
    local = ctx.env_name.strip().lower() in ("local", "testing")
    if logger is not None and not local and _wants_ticks(command, ctx):
        logger.error("command.failed", command=command.name, exc_info=exc)
    return True


async def _emit_command_finished(
    ctx: ConsoleContext, command_name: str, exit_code: int, duration_ms: float
) -> None:
    from karu.console.command import CommandFinished

    app = ctx.app
    events = getattr(app, "events", None)
    if events is None or not events.has_listeners(CommandFinished):
        return
    try:
        await events.dispatch(
            CommandFinished(
                command=command_name,
                exit_code=exit_code,
                duration_ms=round(duration_ms, 3),
            )
        )
    except Exception as exc:
        reporter = getattr(app, "error_reporter", None)
        if reporter is not None:
            await reporter.report(exc, phase="console.event")


async def _run_command(
    command: Command,
    ctx: ConsoleContext,
    isolated_code: int | None,
    *,
    show_traceback: bool,
) -> int:
    started = time.perf_counter()
    exit_code = 1
    cancelled = False
    try:
        if isolated_code is None:
            exit_code = int(await command.handle(ctx))
            return exit_code
        cache = get_attr_without_masking(ctx.app, "cache") if ctx.app is not None else None
        if cache is None:
            ctx.error("--isolated requires a cache manager on the application.")
            return 1
        from karu.cache.stores_extra import has_local_locks

        cfg = getattr(ctx.app, "config", None)
        cluster = bool(getattr(getattr(cfg, "app", None), "cluster", False))
        if ctx.env_name.strip().lower() != "testing" and has_local_locks(cache, cluster=cluster):
            drivers = "database or redis" if cluster else "database, file or redis"
            ctx.error(
                f"--isolated needs a cache that all {'nodes' if cluster else 'processes'} share: "
                f"set CACHE_DRIVER to {drivers}."
            )
            return 1
        if isinstance(command, Isolation):
            lock_name = command.isolation_lock_name(ctx)
            ttl = command.isolation_expires_after()
        else:
            lock_name = f"console:{command.name}"
            ttl = _DEFAULT_ISOLATION_TTL
        lock = cache.lock(lock_name, seconds=ttl)
        if not await lock.acquire():
            ctx.warning(f"Command '{command.name}' is already running (lock '{lock_name}').")
            exit_code = isolated_code
            return exit_code
        try:
            exit_code = int(await command.handle(ctx))
            return exit_code
        finally:
            await lock.release()
    except Exception as exc:
        exit_code = 1
        if isinstance(exc, RuntimeError | ImportError) and _is_missing_extra_error(exc):
            ctx.error(str(exc))
            return 1
        if show_traceback or not _report_failure(command, ctx, exc):
            raise
        return 1
    except BaseException:
        cancelled = True
        raise
    finally:
        if not cancelled:
            await _emit_command_finished(
                ctx, command.name, exit_code, (time.perf_counter() - started) * 1000.0
            )


class Console:
    """Command registry and lifecycle-aware dispatcher for Karu apps."""

    def __init__(
        self,
        app: Any = None,
        commands: Sequence[Any] = (),
        *,
        console: RichConsole | None = None,
        input_fn: InputFn | None = None,
        search_fn: SearchFn | None = None,
        env_name: str | None = None,
        defaults: Sequence[Command] | None = None,
        show_traceback: bool = False,
        base_path: Path | None = None,
    ) -> None:
        self._app = app
        self._console = console if console is not None else RichConsole()
        self._input_fn = input_fn
        self._search_fn = search_fn
        self._show_traceback = show_traceback or os.environ.get("KARU_TRACEBACK") in ("1", "true")
        self._base_path = base_path
        if env_name is not None:
            self._env_name = env_name
        elif app is not None:
            self._env_name = str(app.config.app.env)
        else:
            self._env_name = "production"

        self.commands: dict[str, Command] = {}
        base_commands = (
            defaults
            if defaults is not None
            else (default_commands() if app is not None else standalone_commands())
        )
        for cmd in base_commands:
            self.register(cmd)
        for cmd in commands:
            self.register(cmd)

    def register(self, command: Command) -> None:
        name = getattr(command, "name", "")
        if not name or not isinstance(name, str):
            raise ValueError(f"Command {command!r} must define a non-empty string name.")
        check_params(command)
        self.commands[name] = command

    async def arun(
        self,
        argv: Sequence[str] | None = None,
        *,
        enter_app: bool = True,
    ) -> int:
        raw_args = tuple(sys.argv[1:] if argv is None else argv)
        if not raw_args:
            raw_args = ("list",)
        if raw_args[0] in ("--version", "-V"):
            self._console.print(f"karu {__version__}", markup=False)
            return 0
        cmd_name = "help" if raw_args[0] in _HELP_FLAGS else raw_args[0]
        errors = ConsoleContext(console=self._console)
        command = self.commands.get(cmd_name)
        if command is None:
            errors.error(unknown_command_message(cmd_name, self.commands))
            return 1

        def echo(text: str) -> None:
            self._console.print(text, markup=False, highlight=False, soft_wrap=True)

        try:
            parsed = parse(command, raw_args[1:], echo=echo)
            try:
                return await self.execute(command, parsed.params, enter_app=enter_app)
            finally:
                parsed.close()
        except click.exceptions.Exit as exc:
            return exc.exit_code
        except click.Abort:  # Ctrl+C, or no input, at one of Click's own prompts
            errors.error("Cancelled: the command asked for input and got none.")
            return 1
        except click.ClickException as exc:
            errors.error(exc.format_message())
            if isinstance(exc, click.UsageError) and exc.ctx is not None:
                echo(exc.ctx.get_usage())
            return exc.exit_code

    async def execute(
        self, command: Command, params: Mapping[str, Any], *, enter_app: bool = True
    ) -> int:
        """Run ``command`` with parsed ``params``, inside the app's lifespan when there is one."""
        own, force, isolated_code = split_params(params)
        ctx = ConsoleContext(
            app=self._app,
            console=self._console,
            params=own,
            commands=self.commands,
            input_fn=self._input_fn,
            search_fn=self._search_fn,
            env_name=self._env_name,
            force=force,
            base_path=self._base_path,
        )

        if self._app is None:
            return await _run_command(
                command, ctx, isolated_code, show_traceback=self._show_traceback
            )

        if reload_wanted(command, ctx):
            return await run_reloading(command, ctx)

        if getattr(command, "manages_lifespan", False) or not enter_app:
            async with enter_unit(self._app):
                return await _run_command(
                    command, ctx, isolated_code, show_traceback=self._show_traceback
                )

        wants_ticks = _wants_ticks(command, ctx)
        # A worker or scheduler is held to what a server is, also when it stops after one run.
        if wants_ticks or getattr(command, "production_worker", False):
            self._app.check_production()
        await self._app._startup(hooks=_wants_startup_hooks(command, ctx))
        try:
            async with enter_unit(self._app):
                if wants_ticks:
                    self._app.start_ticks(_tick_process(command))
                return await _run_command(
                    command, ctx, isolated_code, show_traceback=self._show_traceback
                )
        finally:
            await self._app._shutdown()

    def run(self, argv: Sequence[str] | None = None) -> int:
        try:
            return asyncio.run(self.arun(argv))
        except KeyboardInterrupt:
            with contextlib.suppress(Exception):
                self._console.print("Interrupted.", markup=False)
            return 130
