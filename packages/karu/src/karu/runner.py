"""Application runner entrypoint delegating CLI arguments to Console."""

from __future__ import annotations

import dataclasses
import os
import site
import sys
import sysconfig
import traceback
from collections.abc import Sequence
from pathlib import Path

from karu._internal.errors import StartupError
from karu.app import App
from karu.config.env import find_root
from karu.console.builtin import standalone_commands
from karu.console.runner import Console
from karu.log.scrubber import scrub_value
from karu.log.stdlib import forward_stdlib_logs
from karu.options import Options

__all__ = ["run"]

_TRACE_FLAGS = ("--traceback", "--trace")
_STANDALONE_WITHOUT_APP: frozenset[str] = frozenset(
    {"docs:read", "docs:search", "key:generate", "new", "agents:update", "--version", "-V"}
)


def _entry_root() -> Path | None:
    """The project directory of the ``__main__`` script (``None`` for installed tools)."""
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main_file:
        return None
    script = Path(main_file).resolve()
    if any(script.is_relative_to(Path(d).resolve()) for d in _python_dirs()):
        return None
    return find_root(script.parent)


def _python_dirs() -> set[str]:
    """Where Python and installed tools live.

    The whole ``sys.prefix`` counts only in a virtual environment: for a system Python it is
    ``/usr``, and a container's app is often in ``/usr/src/app``.
    """
    dirs = {str(Path(sys.executable).parent), *site.getsitepackages()}
    for scheme in (sysconfig.get_default_scheme(), sysconfig.get_preferred_scheme("user")):
        dirs.update(
            sysconfig.get_path(name, scheme) for name in ("scripts", "purelib", "platlib", "stdlib")
        )
    if sys.prefix != sys.base_prefix:
        dirs.add(sys.prefix)
    return dirs


def run(options: Options, argv: Sequence[str] | None = None) -> int:
    """Build an App from options and execute the Karu console runner.

    A boot failure (``StartupError``) prints the formatted message to stderr and returns
    exit status ``1`` without a Python traceback. Pass ``--traceback`` (or set
    ``KARU_TRACEBACK=1``) to see the full traceback.

    Any other error prints its traceback, redacted as a log line is, and returns ``1`` too. If
    ``sys.excepthook`` was replaced, the error is raised instead, so that the hook gets it.

    Without ``Options.env``/``Options.base_path`` the ``.env`` file is read from the entry
    script's project (``python path/to/app/main.py`` works from any directory), not the cwd.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    show_trace = os.environ.get("KARU_TRACEBACK") in ("1", "true") or any(
        flag in args for flag in _TRACE_FLAGS
    )
    args = [a for a in args if a not in _TRACE_FLAGS]
    if options.env is None and options.base_path is None:
        root = _entry_root()
        if root is not None:
            options = dataclasses.replace(options, base_path=root)
    try:
        if args and args[0] in _STANDALONE_WITHOUT_APP:
            raw_root = getattr(options.env, "root", None) or options.base_path
            base_path = Path(raw_root) if raw_root is not None else None
            console = Console(
                defaults=standalone_commands(),
                show_traceback=show_trace,
                base_path=base_path,
            )
            return console.run(args)
        app = App(options)
        undo_log_forwarding = forward_stdlib_logs(app)
        try:
            console = Console(app=app, commands=app.commands, show_traceback=show_trace)
            return console.run(args)
        finally:
            undo_log_forwarding()
    except StartupError as exc:  # from the App itself, or from its on_startup hooks
        if show_trace:
            text = traceback.format_exc()
        else:
            text = f"{exc}\n(re-run with --traceback or KARU_TRACEBACK=1 for a traceback)"
        print(scrub_value(text, extra_secret_keys=options.log_secret_keys), file=sys.stderr)
        return 1
    except Exception:
        # A hook, such as an error tracker's, gets the error itself.
        if sys.excepthook is not sys.__excepthook__:
            raise
        # Python would print the traceback with the secrets in it.
        text = traceback.format_exc()
        print(scrub_value(text, extra_secret_keys=options.log_secret_keys), file=sys.stderr)
        return 1
