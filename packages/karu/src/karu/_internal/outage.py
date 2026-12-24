"""The errors of the services an app depends on, for code that carries on without them."""

from __future__ import annotations

__all__ = ["service_errors"]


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
