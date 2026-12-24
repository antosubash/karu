"""Console command registry and async/sync dispatcher for Karu."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Sequence
from typing import Any

from rich.console import Console as RichConsole
from rich.text import Text

from karu import __version__
from karu._internal.scope import enter_unit, get_attr_without_masking
from karu.console._args import parse_options
from karu.console._validate import unknown_command_message, unknown_option, value_options
from karu.console.builtin import default_commands, standalone_commands
from karu.console.command import Command, ConsoleContext, InputFn, Isolation, SearchFn

__all__ = ["Console"]

_DEFAULT_ISOLATION_TTL = 3600.0
_HELP_FLAGS = frozenset({"-h", "--help"})


def _print_command_help(console: RichConsole, command: Command) -> None:
    console.print(f"{command.name} — {command.description}", markup=False)
    usage = getattr(command, "usage", None)
    if not usage:
        return
    if isinstance(usage, str):
        console.print(f"Usage: {usage}", markup=False)
        return
    for line in usage:
        console.print(f"Usage: {line}", markup=False)


def _print_error(console: RichConsole, message: str) -> None:
    console.print(Text.assemble(("ERROR", "red"), " ", message), soft_wrap=True, highlight=False)


def _split_common_flags(
    argv: Sequence[str],
) -> tuple[tuple[str, ...], bool, bool, int | None]:
    remaining: list[str] = []
    force = False
    show = False
    isolated_code: int | None = None
    past_separator = False
    for arg in argv:
        if past_separator:
            remaining.append(arg)
            continue
        if arg == "--":
            past_separator = True
            remaining.append(arg)
            continue
        if arg == "--force":
            force = True
        elif arg == "--show":
            show = True
            remaining.append(arg)
        elif arg == "--isolated":
            isolated_code = 0
        elif arg.startswith("--isolated="):
            raw_code = arg.split("=", 1)[1]
            try:
                isolated_code = int(raw_code)
            except ValueError as exc:
                raise ValueError(f"Invalid --isolated exit code: {raw_code!r}.") from exc
        else:
            remaining.append(arg)
    return tuple(remaining), force, show, isolated_code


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


async def _run_command(
    command: Command,
    ctx: ConsoleContext,
    isolated_code: int | None,
) -> int:
    try:
        if isolated_code is None:
            return int(await command.handle(ctx))
        cache = get_attr_without_masking(ctx.app, "cache") if ctx.app is not None else None
        if cache is None:
            ctx.error("--isolated requires a cache manager on the application.")
            return 1
        from karu.cache.stores_extra import has_local_locks

        if ctx.env_name.strip().lower() != "testing" and has_local_locks(cache):
            ctx.error(
                "--isolated needs a cache that all processes share: set CACHE_DRIVER to "
                "database, file or redis."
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
            return isolated_code
        try:
            return int(await command.handle(ctx))
        finally:
            await lock.release()
    except (RuntimeError, ImportError) as exc:
        if _is_missing_extra_error(exc):
            ctx.error(str(exc))
            return 1
        raise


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
    ) -> None:
        self._app = app
        self._console = console if console is not None else RichConsole()
        self._input_fn = input_fn
        self._search_fn = search_fn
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
        if raw_args[0] in _HELP_FLAGS:
            raw_args = ("help",)

        try:
            args, force, show, isolated_code = _split_common_flags(raw_args)
        except ValueError as exc:
            _print_error(self._console, str(exc))
            return 1

        if not args:
            args = ("list",)
        cmd_name = args[0]
        if cmd_name in _HELP_FLAGS:
            cmd_name = "help"
            args = ("help", *args[1:])
        command = self.commands.get(cmd_name)
        if command is None:
            _print_error(self._console, unknown_command_message(cmd_name, self.commands))
            return 1

        for flag in args[1:]:
            if flag == "--":
                break
            if flag in _HELP_FLAGS:
                _print_command_help(self._console, command)
                return 0
        bad_option = unknown_option(command, args[1:])
        if bad_option is not None:
            _print_error(self._console, bad_option)
            return 1

        ctx = ConsoleContext(
            app=self._app,
            console=self._console,
            args=args[1:],
            options={
                **parse_options(args[1:], value_options=value_options(command)),
                "show": show,
                "isolated": isolated_code is not None,
            },
            commands=self.commands,
            input_fn=self._input_fn,
            search_fn=self._search_fn,
            env_name=self._env_name,
            force=force,
        )

        if self._app is None:
            return await _run_command(command, ctx, isolated_code)

        if cmd_name == "serve" or getattr(command, "manages_lifespan", False) or not enter_app:
            async with enter_unit(self._app):
                return await _run_command(command, ctx, isolated_code)

        wants_ticks = _wants_ticks(command, ctx)
        await self._app._startup(hooks=_wants_startup_hooks(command, ctx))
        try:
            async with enter_unit(self._app):
                if wants_ticks:
                    self._app.start_ticks(_tick_process(command))
                return await _run_command(command, ctx, isolated_code)
        finally:
            await self._app._shutdown()

    def run(self, argv: Sequence[str] | None = None) -> int:
        try:
            return asyncio.run(self.arun(argv))
        except KeyboardInterrupt:
            with contextlib.suppress(Exception):
                self._console.print("Interrupted.", markup=False)
            return 130
