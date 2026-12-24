"""A ``ConsoleContext`` that writes to a buffer, for tests that call ``handle()`` themselves."""

from __future__ import annotations

import io
from typing import Any

from rich.console import Console as RichConsole

from karu.console._click import parse_params
from karu.console.command import ConsoleContext


def console_ctx(
    app: Any,
    args: tuple[str, ...] = (),
    *,
    command: Any,
    width: int = 120,
    force_terminal: bool = False,
    **context: Any,
) -> tuple[ConsoleContext, io.StringIO]:
    """Return the context ``command`` gets when it runs with ``args``, and what it prints."""
    out = io.StringIO()
    console = RichConsole(file=out, width=width, force_terminal=force_terminal, no_color=True)
    params = parse_params(command, args)
    return ConsoleContext(app=app, console=console, params=params, **context), out
