"""Shared mutable pool holding the httpx2.AsyncClient reused across fluent clones."""

from __future__ import annotations

from collections.abc import Callable

import httpx2

__all__ = ["IDEMPOTENT_HTTP_METHODS", "ClientPool"]

IDEMPOTENT_HTTP_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


class ClientPool:
    """Owns the single ``httpx2.AsyncClient`` shared by a ``Client`` and its fluent clones."""

    __slots__ = ("client",)

    def __init__(self) -> None:
        self.client: httpx2.AsyncClient | None = None

    def get_or_create(self, factory: Callable[[], httpx2.AsyncClient]) -> httpx2.AsyncClient:
        if self.client is None or self.client.is_closed:
            self.client = factory()
        return self.client

    async def close(self) -> None:
        client = self.client
        self.client = None
        if client is not None and not client.is_closed:
            await client.aclose()
