"""``MonitorBuilder`` extension hook for apps and packages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = ["MonitorBuilder", "TagProvider"]

type TagProvider = Callable[[Any], list[str]]


class MonitorBuilder:
    """Startup builder allowing apps and packages to extend ``karu-monitor``.

    Use via ``karu.builder(r, MonitorBuilder)`` inside any package's ``register(r)`` to attach
    custom tags (for example tenant IDs) to every recorded entry.
    """

    def __init__(self) -> None:
        self._tag_providers: list[TagProvider] = []

    def tag_with(self, provider: TagProvider) -> None:
        """Register a callback that returns extra tags for each recorded entry."""
        self._tag_providers.append(provider)

    @property
    def tag_providers(self) -> tuple[TagProvider, ...]:
        return tuple(self._tag_providers)
