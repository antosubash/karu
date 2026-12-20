"""Bounded Redis connection pool that waits for a free connection and raises typed errors."""

from __future__ import annotations

from typing import Any

from redis.asyncio import BlockingConnectionPool
from redis.exceptions import ConnectionError as RedisConnectionError

from karu._internal.errors import KaruError

__all__ = ["KaruBlockingPool", "RedisPoolTimeoutError"]

_POOL_TIMEOUT_MESSAGE = "No connection available."


class RedisPoolTimeoutError(KaruError, RedisConnectionError):
    """Raised when no pooled Redis connection became free within ``REDIS_POOL_TIMEOUT``."""


class KaruBlockingPool(BlockingConnectionPool):
    """BlockingConnectionPool translating wait timeouts into ``RedisPoolTimeoutError``."""

    async def get_connection(self, command_name: Any = None, *keys: Any, **options: Any) -> Any:
        try:
            return await super().get_connection()
        except RedisConnectionError as exc:
            if not isinstance(exc, RedisPoolTimeoutError) and _POOL_TIMEOUT_MESSAGE in str(exc):
                raise RedisPoolTimeoutError(
                    f"Redis pool exhausted: no connection free within {self.timeout}s "
                    f"(max_connections={self.max_connections}). Raise REDIS_MAX_CONNECTIONS "
                    "or REDIS_POOL_TIMEOUT."
                ) from exc
            raise
