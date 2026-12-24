"""Forward stdlib ``logging`` records to the App logger in processes that run one App."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from karu._internal.scope import current_unit

__all__ = ["ALREADY_LOGGED", "StdlibLogHandler", "forward_stdlib_logs"]

# ``extra=ALREADY_LOGGED`` marks a record whose message also went straight to the App logger.
ALREADY_LOGGED = {"karu_already_logged": True}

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
    """Emit records through the current unit's App logger, or the newest App's outside a unit."""

    def __init__(self) -> None:
        super().__init__()
        self.apps: list[Any] = []
        self.leveled: list[logging.Logger] = []
        self._active = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        # A custom log handler may itself write to stdlib logging: never loop.
        if getattr(record, "karu_already_logged", False) or getattr(self._active, "on", False):
            return
        self._active.on = True
        try:
            unit = current_unit()
            target = getattr(unit.app if unit is not None else self.apps[-1], "logger", None)
            method = next((m for lvl, m in _LEVEL_METHODS if record.levelno >= lvl), "debug")
            fields: dict[str, Any] = {"logger": record.name}
            if record.exc_info:
                fields["exc_info"] = record.exc_info
            getattr(target, method)(record.getMessage(), **fields)
        except Exception:
            self.handleError(record)
        finally:
            self._active.on = False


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
    if handler is None:
        handler = StdlibLogHandler()
        level = logging.getLevelNamesMapping().get(
            app.config.log.level.strip().upper(), logging.INFO
        )
        for log in map(logging.getLogger, _APP_LOGGERS):
            if log.level == logging.NOTSET:
                log.setLevel(level)
                handler.leveled.append(log)
        handler.apps.append(app)
        root.addHandler(handler)
    else:
        handler.apps.append(app)

    def undo() -> None:
        handler.apps.remove(app)
        if handler.apps:
            return
        root.removeHandler(handler)
        for log in handler.leveled:
            log.setLevel(logging.NOTSET)

    return undo
