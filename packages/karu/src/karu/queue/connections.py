"""Declarative queue connections resolved against the App's own resources at first use."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from karu._internal.checks import positive_seconds

__all__ = [
    "BUILTIN_QUEUE_CONNECTIONS",
    "QUEUE_PREFIX_RE",
    "RedisQueueConnection",
    "declare_redis",
    "resolve_queue_connections",
]

BUILTIN_QUEUE_CONNECTIONS = frozenset({"sync", "database", "redis", "discard", "memory"})
QUEUE_PREFIX_RE = re.compile(r"[A-Za-z0-9_.:{}\-]{1,64}")


@dataclass(frozen=True, slots=True)
class RedisQueueConnection:
    """A Redis queue connection declared by Redis connection *name*.

    Register with ``r.queue_connection("audit", driver="redis", redis="default", prefix="aud:")``.
    The driver is built lazily from ``app.redis`` (the App's bounded pool,
    ``REDIS_MAX_CONNECTIONS``), so it is closed with the App and needs no client at registration.
    """

    redis: str = "default"
    prefix: str | None = None  # default: QUEUE_PREFIX
    retry_after: float | None = None  # default: QUEUE_RETRY_AFTER

    is_shared = True

    def problems(self, name: str) -> list[Exception]:
        found: list[Exception] = []
        if not self.redis or not isinstance(self.redis, str):
            found.append(
                ValueError(f"queue_connection({name!r}): redis= must be a connection name.")
            )
        if self.prefix is not None and not QUEUE_PREFIX_RE.fullmatch(self.prefix):
            found.append(
                ValueError(
                    f"queue_connection({name!r}): prefix {self.prefix!r} is invalid: use 1-64 "
                    "characters from letters, digits and _ - . : { }."
                )
            )
        if self.retry_after is not None:
            try:
                positive_seconds(f"queue_connection({name!r}): retry_after", self.retry_after)
            except ValueError as exc:
                found.append(exc)
        return found

    def build(self, app: Any, clock: Any) -> Any:
        from karu.queue.redis_driver import RedisDriver

        return RedisDriver(
            app.redis.from_(self.redis),
            prefix=self.prefix if self.prefix is not None else str(app.config.queue.prefix),
            retry_after=(
                self.retry_after
                if self.retry_after is not None
                else float(app.config.queue.retry_after)
            ),
            clock=clock,
        )


def resolve_queue_connections(app: Any, declared: dict[str, Any], clock: Any) -> dict[str, Any]:
    """Replace declarative specs with drivers built from the App's resources."""
    return {
        name: item.build(app, clock) if isinstance(item, RedisQueueConnection) else item
        for name, item in declared.items()
    }


def declare_redis(
    problems: list[Exception],
    name: str,
    driver: str,
    redis: str,
    prefix: str | None,
    retry_after: float | None,
) -> RedisQueueConnection | None:
    """Build the spec for ``Registrar.queue_connection(name, driver="redis", ...)``."""
    if driver.strip().lower() != "redis":
        problems.append(
            ValueError(
                f"queue_connection({name!r}): unsupported driver {driver!r} "
                "(declare 'redis' or pass a Driver instance)."
            )
        )
        return None
    spec = RedisQueueConnection(redis=redis, prefix=prefix, retry_after=retry_after)
    problems.extend(spec.problems(name))
    return spec
