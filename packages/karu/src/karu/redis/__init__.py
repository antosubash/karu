"""Named async Redis pools and JSON-only cache/session stores for Karu."""

from typing import TYPE_CHECKING, Any

from karu.redis.connections import Connections
from karu.redis.stores import RedisCacheStore, RedisSessionStore

if TYPE_CHECKING:
    from karu.redis.pool import RedisPoolTimeoutError

__all__ = ["Connections", "RedisCacheStore", "RedisPoolTimeoutError", "RedisSessionStore"]


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        # Lazy: the pool error subclasses redis-py's ConnectionError, importing redis.asyncio.
        if name == "RedisPoolTimeoutError":
            from karu.redis.pool import RedisPoolTimeoutError

            return RedisPoolTimeoutError
        raise AttributeError(name)
