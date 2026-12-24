"""Shared mutable pool tracking httpx2.AsyncClient instances across fluent clones."""

from __future__ import annotations

import httpx2

__all__ = ["IDEMPOTENT_HTTP_METHODS", "ClientPool"]

IDEMPOTENT_HTTP_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


class ClientPool:
    """Owns every ``httpx2.AsyncClient`` created by a ``Client`` and its clones."""

    __slots__ = ("_clients",)

    def __init__(self) -> None:
        self._clients: list[httpx2.AsyncClient] = []

    def track(self, client: httpx2.AsyncClient) -> None:
        self._clients.append(client)

    async def close(self) -> None:
        clients = list(self._clients)
        self._clients.clear()
        for client in clients:
            if not client.is_closed:
                await client.aclose()
