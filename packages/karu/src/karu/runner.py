"""Application runner entrypoint delegating CLI arguments to Console."""

from __future__ import annotations

import dataclasses
import os
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from karu._internal.errors import StartupError
from karu.app import App
from karu.config.env import find_root
from karu.console.runner import Console
from karu.options import Options

__all__ = ["run"]

_TRACE_FLAGS = ("--traceback", "--trace")
# Pydantic AI prints a banner on the first run and looks for updates online once a day. Neither
# belongs in an app's own output, and it offers only these variables to turn them off.
_QUIET_LIBRARIES = ("PYDANTIC_AI_NO_BANNER", "PYDANTIC_AI_NO_VERSION_CHECK")


def _entry_root() -> Path | None:
    """The project directory of the ``__main__`` script (``None`` for installed tools)."""
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main_file:
        return None
    script = Path(main_file).resolve()
    for prefix in {sys.prefix, sys.base_prefix, sys.exec_prefix}:
        if script.is_relative_to(Path(prefix).resolve()):
            return None
    return find_root(script.parent)


def run(options: Options, argv: Sequence[str] | None = None) -> int:
    """Build an App from options and execute the Karu console runner.

    A boot failure (``StartupError``) prints the formatted message to stderr and returns
    exit status ``1`` without a Python traceback. Pass ``--traceback`` (or set
    ``KARU_TRACEBACK=1``) to see the full traceback.

    Without ``Options.env``/``Options.base_path`` the ``.env`` file is read from the entry
    script's project (``python path/to/app/main.py`` works from any directory), not the cwd.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    show_trace = os.environ.get("KARU_TRACEBACK") in ("1", "true") or any(
        flag in args for flag in _TRACE_FLAGS
    )
    args = [a for a in args if a not in _TRACE_FLAGS]
    for quiet in _QUIET_LIBRARIES:
        os.environ.setdefault(quiet, "1")
    if options.env is None and options.base_path is None:
        root = _entry_root()
        if root is not None:
            options = dataclasses.replace(options, base_path=root)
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
