"""Default per-App error reporter that logs through the App's own logger."""

from __future__ import annotations

import contextlib
import sys
import traceback
from typing import Any

from karu.log.scrubber import scrub_value

__all__ = ["AppErrorReporter"]

_RESERVED_CONTEXT_KEYS = frozenset(
    {"event", "error", "error_type", "exc_info", "exception", "stack_info"}
)


class AppErrorReporter:
    """Default ErrorReporterProtocol implementation logging to the App's own logger."""

    __slots__ = ("_app",)

    def __init__(self, app: Any) -> None:
        self._app = app

    async def report(self, exc: BaseException, **context: Any) -> None:
        app_logger = self._app.logger
        if app_logger is None:
            return
        # Keys the log call sets itself (or structlog reserves) must never collide with caller
        # context: a TypeError here used to drop the report silently.
        safe = {(f"ctx_{k}" if k in _RESERVED_CONTEXT_KEYS else k): v for k, v in context.items()}
        try:
            app_logger.error(
                "app.error", error_type=type(exc).__name__, error=str(exc), exc_info=exc, **safe
            )
        except Exception as log_exc:
            # Never suppress silently: fall back to a minimal line on stderr.
            with contextlib.suppress(Exception):
                trace = "".join(traceback.format_exception(exc))
                line = f"app.error (reporter failed: {log_exc!r})\n{trace}"
                keys = self._app.options.log_secret_keys
                sys.stderr.write(str(scrub_value(line, extra_secret_keys=keys)))
