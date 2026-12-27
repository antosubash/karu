"""The errors of the services an app depends on, for code that carries on without them."""

from __future__ import annotations

__all__ = ["is_unreachable", "service_errors"]


def service_errors() -> tuple[type[Exception], ...]:
    """What is raised when Redis or a database can't be reached or refuses, as when it is full."""
    errors: list[type[Exception]] = [OSError]  # TimeoutError is an OSError
    try:
        from karu.db.errors import DBError
    except ImportError:
        pass
    else:
        errors.append(DBError)
    try:
        from redis.exceptions import RedisError
    except ImportError:
        pass
    else:
        errors.append(RedisError)
    return tuple(errors)


def is_unreachable(exc: Exception) -> bool:
    """Whether Redis or a database was away or busy, so that the same call can work later."""
    if isinstance(exc, OSError):  # TimeoutError is an OSError
        return True
    try:
        from karu.db.errors import is_database_away
    except ImportError:
        pass
    else:
        if is_database_away(exc):
            return True
    try:
        from redis.exceptions import ConnectionError as RedisConnectionError
        from redis.exceptions import TimeoutError as RedisTimeoutError
    except ImportError:
        return False
    return isinstance(exc, (RedisConnectionError, RedisTimeoutError))
