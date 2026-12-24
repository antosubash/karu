"""Forward stdlib ``logging`` records to the App logger in processes that run one App."""

from __future__ import annotations

import contextlib
import logging
import sys
import threading
import traceback
from collections.abc import Callable, Collection
from typing import Any

from karu._internal.scope import current_unit
from karu.log.logger import level_number
from karu.log.scrubber import scrub_value

__all__ = ["RedactingFormatter", "StdlibLogHandler", "forward_stdlib_logs"]

# Loggers that follow LOG_LEVEL. Libraries keep the stdlib default (WARNING): some of them
# write full URLs, tokens included, at INFO.
_APP_LOGGERS = ("karu", "app")

_LEVEL_METHODS = (
    (logging.CRITICAL, "critical"),
    (logging.ERROR, "error"),
    (logging.WARNING, "warning"),
    (logging.INFO, "info"),
)


class StdlibLogHandler(logging.Handler):
    """Emit records through the logger of the current unit's App, else of the newest App."""

    def __init__(self) -> None:
        super().__init__()
        self.apps: list[Any] = []
        self.leveled: list[logging.Logger] = []
        self._active = threading.local()

    def current_app(self) -> Any:
        # An App with its own logger never joins ``apps``: its records go to the newest one.
        unit = current_unit()
        return unit.app if unit is not None and unit.app in self.apps else self.apps[-1]

    def emit(self, record: logging.LogRecord) -> None:
        # A custom log handler may itself write to stdlib logging: never loop.
        if getattr(self._active, "on", False):
            return
        self._active.on = True
        try:
            method = next((m for lvl, m in _LEVEL_METHODS if record.levelno >= lvl), "debug")
            fields: dict[str, Any] = {"logger": record.name}
            if record.exc_info:
                fields["exc_info"] = record.exc_info
            getattr(self.current_app().logger, method)(record.getMessage(), **fields)
        except Exception:
            self.handleError(record)
        finally:
            self._active.on = False

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802
        """Print what went wrong, as ``logging`` does, but with secrets redacted."""
        if not logging.raiseExceptions:
            return
        with contextlib.suppress(Exception):  # a log call must not raise
            sys.stderr.write(f"--- Logging error ---\n{self._describe_error(record)}\n")

    def _describe_error(self, record: logging.LogRecord) -> str:
        keys = self.current_app().options.log_secret_keys
        try:
            details = repr(scrub_value((record.msg, record.args), extra_secret_keys=keys))
        except Exception:
            details = "(can't be printed)"
        text = f"{traceback.format_exc()}Message and arguments: {details}"
        return str(scrub_value(text, extra_secret_keys=keys))


class RedactingFormatter(logging.Formatter):
    """The default format, with secrets redacted in the message and the traceback."""

    def __init__(self, secret_keys: Collection[str] = ()) -> None:
        super().__init__()
        self._secret_keys = secret_keys

    def format(self, record: logging.LogRecord) -> str:
        return str(scrub_value(super().format(record), extra_secret_keys=self._secret_keys))


def forward_stdlib_logs(app: Any) -> Callable[[], None]:
    """Send stdlib log records to ``app.logger`` and return a function that undoes it.

    Does nothing when the process already configured logging (the root logger has a handler) or
    the App has its own ``Options.logger``, which may write to stdlib logging itself. Apps that
    run in one process share the handler; the last one to stop removes it.
    """
    root = logging.getLogger()
    handler = next((h for h in root.handlers if isinstance(h, StdlibLogHandler)), None)
    if app.options.logger is not None or (root.handlers and handler is None):
        return lambda: None
    is_new = handler is None
    if handler is None:
        handler = StdlibLogHandler()
        level = level_number(app.config.log.level)
        for log in map(logging.getLogger, _APP_LOGGERS):
            if log.level == logging.NOTSET:
                log.setLevel(level)
                handler.leveled.append(log)
    handler.apps.append(app)  # before attaching: ``emit`` needs an app
    if is_new:
        root.addHandler(handler)

    def undo() -> None:
        handler.apps.remove(app)
        if handler.apps:
            return
        root.removeHandler(handler)
        for log in handler.leveled:
            log.setLevel(logging.NOTSET)

    return undo
