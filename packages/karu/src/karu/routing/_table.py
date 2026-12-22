"""Route table summary dataclass and middleware-aware table builder."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu._internal.routepattern import WEBSOCKET_METHOD

if TYPE_CHECKING:
    from karu.middleware.base import MiddlewareStacks
    from karu.routing.matcher import CompiledRoute

__all__ = [
    "ROUTE_LIST_KEYS",
    "RouteTableEntry",
    "build_route_table",
    "format_route_list_items",
    "middleware_name",
]

ROUTE_LIST_KEYS = (
    "methods",
    "uri",
    "name",
    "domain",
    "stack",
    "middleware_count",
    "stack_middleware_count",
    "global_middleware_count",
    "middleware_names",
)


def middleware_name(entry: Any) -> str:
    """Human-readable middleware label: the wrapped function's or the class's name."""
    fn = getattr(entry, "_fn", None)
    if fn is not None:
        return str(getattr(fn, "__qualname__", getattr(fn, "__name__", type(fn).__name__)))
    return type(entry).__name__


@dataclass(frozen=True, slots=True)
class RouteTableEntry:
    """Serializable route summary for CLI `route:list` output."""

    methods: tuple[str, ...]
    uri: str
    name: str
    domain: str
    stack: str
    middleware_count: int
    stack_middleware_count: int = 0
    global_middleware_count: int = 0
    middleware_names: tuple[str, ...] = ()


def build_route_table(
    routes: Sequence[CompiledRoute],
    *,
    middleware: MiddlewareStacks | None = None,
) -> list[RouteTableEntry]:
    """Build RouteTableEntry items including stack and global middleware counts."""
    global_items = middleware.global_.items() if middleware is not None else ()
    global_count = len(global_items)
    entries: list[RouteTableEntry] = []
    for route in routes:
        stack_items: tuple[Any, ...] = ()
        if middleware is not None:
            stack_items = middleware.for_name(route.stack).without(route.without_middleware)
        stack_count = len(stack_items)
        names = tuple(middleware_name(m) for m in (*global_items, *stack_items, *route.middleware))
        entries.append(
            RouteTableEntry(
                methods=route.methods,
                uri=route.pattern.raw,
                name=route.name,
                domain=route.domain,
                stack=route.stack,
                middleware_count=len(route.middleware) + stack_count,
                stack_middleware_count=stack_count,
                global_middleware_count=global_count,
                middleware_names=names,
            )
        )
    return entries


def format_route_list_items(
    entries: Sequence[Any], health_path: str | None, ready_path: str | None = None
) -> list[tuple[str, str, str, str, str, int, int, int, list[str]]]:
    """Convert route entries and optional health/readiness routes into route:list tuples."""
    items: list[tuple[str, str, str, str, str, int, int, int, list[str]]] = [
        (
            "|".join("WS" if m == WEBSOCKET_METHOD else m for m in e.methods),
            e.uri,
            e.name or "-",
            e.domain or "-",
            e.stack,
            int(e.middleware_count),
            int(getattr(e, "stack_middleware_count", 0)),
            int(getattr(e, "global_middleware_count", 0)),
            [str(n) for n in getattr(e, "middleware_names", ())],
        )
        for e in entries
    ]
    if health_path:
        items.append(("GET|HEAD", health_path, "health", "-", "bare", 0, 0, 0, []))
    if ready_path:
        items.append(("GET|HEAD", ready_path, "ready", "-", "bare", 0, 0, 0, []))
    return items
