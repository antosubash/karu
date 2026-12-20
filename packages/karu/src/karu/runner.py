"""Application runner entrypoint delegating CLI arguments to Console."""

from __future__ import annotations

from collections.abc import Sequence

from karu.app import App
from karu.console.runner import Console
from karu.options import Options

__all__ = ["run"]


def run(options: Options, argv: Sequence[str] | None = None) -> int:
    """Build an App from options and execute the Karu console runner."""
    app = App(options)
    console = Console(app=app, commands=app.commands)
    return console.run(argv)
