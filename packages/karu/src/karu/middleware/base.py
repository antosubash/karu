"""Middleware protocol, stack composition, and default Karu middleware stack groups."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from karu._internal.asyncfn import require_async_callable

if TYPE_CHECKING:
    from karu.web.request import Request
    from karu.web.response import Response

type Next = Callable[[Request], Awaitable[Response]]
type MiddlewareFn = Callable[[Request, Next], Awaitable[Response]]

__all__ = [
    "Middleware",
    "MiddlewareFn",
    "MiddlewareStack",
    "MiddlewareStacks",
    "compose",
    "exclude_middleware",
    "middleware_func",
]


@runtime_checkable
class Middleware(Protocol):
    """Contract implemented by all Karu HTTP middleware classes."""

    async def handle(self, request: Request, next: Next) -> Response: ...


class _FuncMiddleware:
    __slots__ = ("_fn",)

    def __init__(self, fn: MiddlewareFn) -> None:
        self._fn = fn

    async def handle(self, request: Request, next: Next) -> Response:
        return await self._fn(request, next)

    def __repr__(self) -> str:
        name = getattr(self._fn, "__name__", repr(self._fn))
        return f"middleware_func({name})"


def middleware_func(fn: MiddlewareFn) -> Middleware:
    """Wrap an async `(request, next) -> Response` callable as a Middleware instance."""
    return _FuncMiddleware(fn)


def as_middleware(item: Any) -> Middleware:
    """Return ``item`` as a Middleware, or raise ``TypeError`` for what can't be one."""
    if isinstance(item, Middleware):
        handle = getattr(item, "handle", None)
        if handle is not None:
            require_async_callable(handle, kind="middleware", where=type(item).__name__)
        return item
    if callable(item):
        require_async_callable(item, kind="middleware", where=getattr(item, "__name__", "?"))
        return _FuncMiddleware(item)
    raise TypeError(f"Expected Middleware or callable, got {type(item).__name__}.")


def _matches_target(entry: Any, target: Any) -> bool:
    if entry is target or entry == target:
        return True
    if isinstance(target, type) and isinstance(entry, target):
        return True
    return isinstance(entry, _FuncMiddleware) and entry._fn is target


def exclude_middleware(items: Sequence[Any], excluded: Sequence[Any]) -> tuple[Any, ...]:
    """Return ``items`` without those matching a class, instance or function in ``excluded``."""
    if not excluded:
        return tuple(items)
    return tuple(
        entry for entry in items if not any(_matches_target(entry, target) for target in excluded)
    )


class MiddlewareStack:
    """Ordered mutable collection of middleware supporting prepend, remove, and replace."""

    def __init__(self, items: Sequence[Any] = ()) -> None:
        self._items: list[Middleware] = [as_middleware(item) for item in items]

    def append(self, *items: Any) -> MiddlewareStack:
        for item in items:
            self._items.append(as_middleware(item))
        return self

    def prepend(self, *items: Any) -> MiddlewareStack:
        for item in reversed(items):
            self._items.insert(0, as_middleware(item))
        return self

    def remove(self, target: Any) -> MiddlewareStack:
        self._items = list(exclude_middleware(self._items, (target,)))
        return self

    def replace(self, target: Any, replacement: Any) -> MiddlewareStack:
        new_mw = as_middleware(replacement)
        self._items = [new_mw if _matches_target(entry, target) else entry for entry in self._items]
        return self

    def items(self) -> tuple[Middleware, ...]:
        return tuple(self._items)

    def without(self, excluded: Sequence[Any]) -> tuple[Middleware, ...]:
        return exclude_middleware(self._items, excluded)

    def __len__(self) -> int:
        return len(self._items)


_STACK_ATTRIBUTES = {
    "global": "global_",
    "web": "web",
    "api": "api",
    "bare": "bare",
    "reverb": "reverb",
}


@dataclass(slots=True)
class MiddlewareStacks:
    """Standard Karu middleware stacks (global, web, api, bare, and reverb)."""

    global_: MiddlewareStack = field(default_factory=MiddlewareStack)
    web: MiddlewareStack = field(default_factory=MiddlewareStack)
    api: MiddlewareStack = field(default_factory=MiddlewareStack)
    bare: MiddlewareStack = field(default_factory=MiddlewareStack)
    reverb: MiddlewareStack = field(default_factory=MiddlewareStack)

    def for_name(self, name: str) -> MiddlewareStack:
        attribute = _STACK_ATTRIBUTES.get(name.strip().lower())
        if attribute is None:
            raise ValueError(f"Unknown middleware stack: {name!r}.")
        stack: MiddlewareStack = getattr(self, attribute)
        return stack


def compose(stack: Sequence[Any], handler: Next) -> Next:
    """Compose middleware so the first item in stack runs outermost."""
    return chain([as_middleware(item) for item in stack], handler)


def chain(stack: Sequence[Middleware], handler: Next) -> Next:
    """Like ``compose``, for items that ``as_middleware`` has checked, as those of a stack are."""
    current = handler
    for mw in reversed(stack):

        def _wrap(next_fn: Next, current_mw: Middleware) -> Next:
            async def _step(request: Request) -> Response:
                return await current_mw.handle(request, next_fn)

            return _step

        current = _wrap(current, mw)
    return current
