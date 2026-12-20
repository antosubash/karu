"""The ``head`` template global: callable *and* usable directly as a default ``Head``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from karu.head.head import Head

__all__ = ["HeadGlobal"]


class HeadGlobal:
    """Template global named ``head``.

    ``head()`` returns a fresh ``Head`` (the original spelling). Because a render context key
    called ``head`` is the natural name for a page's ``Head``, the global also behaves like a
    default ``Head`` itself: ``{% if head %}{{ head.render() }}{% endif %}`` works whether or not
    the page passed ``head`` (a page-supplied ``head`` always wins over this global).
    """

    __slots__ = ("_factory",)

    def __init__(self, factory: Callable[[], Head]) -> None:
        self._factory = factory

    def __call__(self) -> Head:
        return self._factory()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(self._factory(), name)

    def __bool__(self) -> bool:
        return True
