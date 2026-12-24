"""Shared base for fakes that take over one of an App's services inside a ``with`` block."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self

__all__ = ["InstalledFake", "swap_interceptor"]


def swap_interceptor(target: Any, hook: Any) -> Any:
    """Set ``target``'s interceptor and return the one it had."""
    previous = target.interceptor
    target.set_interceptor(hook)
    return previous


class InstalledFake:
    """Install ``hook`` on enter and put back whatever was there on exit (sync or async).

    ``swap(hook)`` installs a hook and returns the previous one. Previous hooks are kept on a
    stack, so entering the same fake twice still restores the original.
    """

    def __init__(self, swap: Callable[[Any], Any], hook: Any) -> None:
        self._swap = swap
        self._hook = hook
        self._replaced: list[Any] = []

    def __enter__(self) -> Self:
        self._replaced.append(self._swap(self._hook))
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._replaced:
            self._swap(self._replaced.pop())

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.__exit__(exc_type, exc, tb)
