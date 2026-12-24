"""Per-instance named async Redis connection registry (zero global state)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

__all__ = ["Connections"]


class Connections:
    """Lazy per-instance pool manager for named redis.asyncio.Redis clients."""

    def __init__(
        self,
        connections: Mapping[str, str] | None = None,
        *,
        default_url: str | None = None,
        decode_responses: bool = False,
        max_connections: int = 50,
        pool_timeout: float = 5.0,
    ) -> None:
        if int(max_connections) < 1:
            raise ValueError("Redis max_connections must be >= 1.")
        if float(pool_timeout) <= 0:
            raise ValueError("Redis pool_timeout must be > 0 seconds.")
        self._max_connections = int(max_connections)
        self._pool_timeout = float(pool_timeout)
        self._urls: dict[str, tuple[str, bool]] = {}
        self._clients: dict[str, Any] = {}
        if default_url:
            self.add("default", default_url, decode_responses=decode_responses)
        if connections:
            for name, url in connections.items():
                self.add(name, url, decode_responses=decode_responses)

    def add(self, name: str, url: str, *, decode_responses: bool = False) -> None:
        """Register a named Redis connection, or replace one that hasn't been used yet.

        Raises ``ValueError`` when the connection is open with other settings: ``remove()`` it
        first, because its client would keep talking to the old URL.
        """
        if not name:
            raise ValueError("Redis connection name must be non-empty.")
        if not url:
            raise ValueError(f"Redis URL for connection {name!r} must be non-empty.")
        entry = (url, decode_responses)
        if name in self._clients and self._urls[name] != entry:
            raise ValueError(
                f"Redis connection {name!r} is already open; "
                f"call `await connections.remove({name!r})` before you change it."
            )
        self._urls[name] = entry

    def names(self) -> tuple[str, ...]:
        """Return all registered Redis connection names."""
        return tuple(self._urls)

    def from_(self, name: str = "default") -> Any:
        """Lazily construct and return the async Redis client for the given name."""
        client = self._clients.get(name)
        if client is not None:
            return client
        entry = self._urls.get(name)
        if entry is None:
            raise KeyError(f"Unknown Redis connection: {name!r}.")
        url, decode_responses = entry
        import redis.asyncio as aioredis

        from karu.redis.pool import KaruBlockingPool

        pool = KaruBlockingPool.from_url(
            url,
            max_connections=self._max_connections,
            timeout=self._pool_timeout,
            decode_responses=decode_responses,
        )
        client = aioredis.Redis.from_pool(pool)
        self._clients[name] = client
        return client

    async def remove(self, name: str) -> bool:
        """Unregister a named connection and close its active client if created."""
        existed = self._urls.pop(name, None) is not None
        client = self._clients.pop(name, None)
        if client is not None:
            await client.aclose()
            return True
        return existed

    async def close(self) -> None:
        """Close all open async Redis clients, then raise the errors of any that failed."""
        clients = list(self._clients.values())
        self._clients.clear()
        results = await asyncio.gather(
            *(client.aclose() for client in clients), return_exceptions=True
        )
        errors = [result for result in results if isinstance(result, Exception)]
        if errors:
            raise ExceptionGroup("Could not close every Redis connection.", errors)
