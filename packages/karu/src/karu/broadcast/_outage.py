"""Log an outage once when it starts and once when it is over, not at every attempt."""

from __future__ import annotations

import logging

__all__ = ["OutageLog"]


class OutageLog:
    """Tracks whether ``what`` works. An error that isn't about the connection is always logged."""

    def __init__(self, logger: logging.Logger, what: str) -> None:
        self._logger = logger
        self._what = what
        self._down = False

    def failed(self, exc: Exception) -> None:
        from redis import exceptions as redis

        if not isinstance(exc, (OSError, redis.ConnectionError, redis.TimeoutError)):
            self._logger.error("%s failed", self._what, exc_info=exc)
        elif not self._down:
            self._down = True
            self._logger.warning(
                "%s can't reach Redis and keeps trying: %s", self._what, exc or type(exc).__name__
            )

    def worked(self) -> None:
        if self._down:
            self._down = False
            self._logger.warning("%s is connected to Redis again", self._what)
