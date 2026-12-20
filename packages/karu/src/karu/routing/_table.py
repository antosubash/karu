"""Route table summary dataclass and middleware-aware table builder."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from karu._internal.routepattern import WEBSOCKET_METHOD

if TYPE_CHECKING:
    from karu.middleware.base import MiddlewareStacks
    from karu.routing.matcher import CompiledRoute

__all__ = ["ROUTE_LIST_KEYS", "RouteTableEntry", "build_route_table", "format_route_list_items"]

ROUTE_LIST_KEYS = (
    "methods",
    "uri",
    "name",
    "domain",
    "stack",
    "middleware_count",
    "stack_middleware_count",
    "global_middleware_count",
)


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


def build_route_table(
    routes: Sequence[CompiledRoute],
    *,
    middleware: MiddlewareStacks | None = None,
) -> list[RouteTableEntry]:
    """Build RouteTableEntry items including stack and global middleware counts."""
    global_count = len(middleware.global_) if middleware is not None else 0
    entries: list[RouteTableEntry] = []
    for route in routes:
        stack_count = 0
        if middleware is not None:
            stack_count = len(middleware.for_name(route.stack).without(route.without_middleware))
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
            )
        )
    return entries


def format_route_list_items(
    entries: Sequence[Any], health_path: str | None
) -> list[tuple[str, str, str, str, str, int, int, int]]:
    """Convert route entries and optional health route into route:list tuples."""
    items = [
        (
            "|".join("WS" if m == WEBSOCKET_METHOD else m for m in e.methods),
            e.uri,
            e.name or "-",
            e.domain or "-",
            e.stack,
            int(e.middleware_count),
            int(getattr(e, "stack_middleware_count", 0)),
            int(getattr(e, "global_middleware_count", 0)),
        )
        for e in entries
    ]
    if health_path:
        items.append(("GET|HEAD", health_path, "health", "-", "bare", 0, 0, 0))
    return items
