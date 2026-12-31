"""Watcher protocol and ``MonitorBuilder`` extension hook for apps and packages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from karu import Registrar

__all__ = ["MonitorBuilder", "TagProvider", "Watcher"]

type TagProvider = Callable[[Any], list[str]]


@runtime_checkable
class Watcher(Protocol):
    """Protocol implemented by custom monitor watchers registered via ``MonitorBuilder``."""

    name: str

    def register(self, registrar: Registrar) -> None:
        """Attach hooks to ``registrar`` during application boot."""


class MonitorBuilder:
    """Startup builder allowing apps and packages to extend ``karu-monitor``.

    Use via ``karu.builder(r, MonitorBuilder)`` inside any package's ``register(r)``.
    """

    def __init__(self) -> None:
        self._watchers: list[Watcher] = []
        self._tag_providers: list[TagProvider] = []

    def watch(self, watcher: Watcher) -> None:
        """Register an additional ``Watcher``."""
        self._watchers.append(watcher)

    def tag_with(self, provider: TagProvider) -> None:
        """Register a callback that returns extra tags for each recorded entry."""
        self._tag_providers.append(provider)

    @property
    def watchers(self) -> tuple[Watcher, ...]:
        return tuple(self._watchers)

    @property
    def tag_providers(self) -> tuple[TagProvider, ...]:
        return tuple(self._tag_providers)
