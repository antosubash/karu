"""Application runner entrypoint delegating CLI arguments to Console."""

from __future__ import annotations

import os
import sys
import traceback
from collections.abc import Sequence

from karu._internal.errors import StartupError
from karu.app import App
from karu.console.runner import Console
from karu.options import Options

__all__ = ["run"]

_TRACE_FLAGS = ("--traceback", "--trace")


def run(options: Options, argv: Sequence[str] | None = None) -> int:
    """Build an App from options and execute the Karu console runner.

    A boot failure (``StartupError``) prints the formatted message to stderr and returns
    exit status ``1`` without a Python traceback. Pass ``--traceback`` (or set
    ``KARU_TRACEBACK=1``) to see the full traceback.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    show_trace = os.environ.get("KARU_TRACEBACK") in ("1", "true") or any(
        flag in args for flag in _TRACE_FLAGS
    )
    args = [a for a in args if a not in _TRACE_FLAGS]
    try:
        app = App(options)
    except StartupError as exc:
        if show_trace:
            traceback.print_exc()
        else:
            print(str(exc), file=sys.stderr)
            print("(re-run with --traceback or KARU_TRACEBACK=1 for a traceback)", file=sys.stderr)
        return 1
    console = Console(app=app, commands=app.commands)
    return console.run(args)
