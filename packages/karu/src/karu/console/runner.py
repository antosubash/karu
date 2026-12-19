"""Console command registry and async/sync dispatcher for Karu."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Sequence
from typing import Any

from rich.console import Console as RichConsole

from karu import __version__
from karu._internal.scope import enter_unit
from karu.console.builtin import default_commands, standalone_commands
from karu.console.command import Command, ConsoleContext, InputFn, SearchFn

__all__ = ["Console"]


def _split_common_flags(argv: Sequence[str]) -> tuple[tuple[str, ...], bool, bool]:
    remaining: list[str] = []
    force = False
    show = False
    for arg in argv:
        if arg == "--force":
            force = True
        elif arg == "--show":
            show = True
            remaining.append(arg)
        else:
            remaining.append(arg)
    return tuple(remaining), force, show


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
        args = tuple(sys.argv[1:] if argv is None else argv)
        if not args:
            args = ("list",)
        if args[0] in ("--version", "-V"):
            self._console.print(f"karu {__version__}", markup=False)
            return 0

        cmd_name = args[0]
        command = self.commands.get(cmd_name)
        if command is None:
            self._console.print(f"[red]ERROR[/red] Unknown command: {cmd_name}")
            return 1

        rest, force, show = _split_common_flags(args[1:])
        ctx = ConsoleContext(
            app=self._app,
            console=self._console,
            args=rest,
            options={"show": show},
            commands=self.commands,
            input_fn=self._input_fn,
            search_fn=self._search_fn,
            env_name=self._env_name,
            force=force,
        )

        if self._app is None:
            return int(await command.handle(ctx))

        if cmd_name == "serve" or not enter_app:
            async with enter_unit(self._app):
                return int(await command.handle(ctx))

        async with self._app, enter_unit(self._app):
            return int(await command.handle(ctx))

    def run(self, argv: Sequence[str] | None = None) -> int:
        try:
            return asyncio.run(self.arun(argv))
        except KeyboardInterrupt:
            with contextlib.suppress(Exception):
                self._console.print("Interrupted.", markup=False)
            return 130
