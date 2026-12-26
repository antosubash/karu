"""Compiled route matcher, boot-time conflict validator, and URL reverse resolver."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from karu._internal.errors import StartupError
from karu._internal.hostpattern import match_host
from karu._internal.routepattern import (
    PARAM_TYPE_PATTERNS,
    WEBSOCKET_METHOD,
    CompiledPattern,
    Segment,
    expand_optional_segments,
    match_segments,
    normalize_path,
    normalize_uri,
    parse_pattern,
    patterns_conflict,
    specificity_key,
)
from karu.routing._table import RouteTableEntry, build_route_table
from karu.routing._trie import ConflictTrie, MatchTrie
from karu.urls.generator import Generator, ResolvedRoute

if TYPE_CHECKING:
    from karu.openapi.config import OpenAPIMeta
    from karu.routing.router import Handler, Route
    from karu.web.body import Limits

__all__ = [
    "CompiledRoute",
    "CompiledRouter",
    "MatchResult",
    "RouteTableEntry",
    "compile_router",
    "validate_routes",
]


@dataclass(frozen=True, slots=True)
class CompiledRoute:
    """Immutable compiled route ready for fast specificity-ordered matching."""

    methods: tuple[str, ...]
    pattern: CompiledPattern
    handler: Handler
    name: str
    domain: str
    stack: str
    middleware: tuple[Any, ...]
    without_middleware: tuple[Any, ...]
    limits: Limits | None
    timeout: float | None
    constraints: dict[str, Callable[[str], bool]]
    json_only: bool | None
    variants: tuple[tuple[Segment, ...], ...]
    specificity: tuple[int, int, tuple[int, ...], int]
    precognitive: bool = False
    shareable: bool = False
    error_views: str = ""
    openapi: OpenAPIMeta | None = None
    param_types: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MatchResult:
    """Outcome of matching a request (method, path, host) against CompiledRouter."""

    kind: Literal["match", "method_not_allowed", "options", "fallback", "not_found"]
    route: CompiledRoute | None = None
    params: dict[str, str] = field(default_factory=dict)
    allow: tuple[str, ...] = ()


def _compile_single(route: Route) -> tuple[CompiledRoute | None, list[ValueError]]:
    errors: list[ValueError] = []
    if not route.methods:
        errors.append(ValueError(f"Route {route.uri!r} declares no HTTP methods."))
    methods = tuple(dict.fromkeys(m.strip().upper() for m in route.methods if m.strip()))
    if not methods:
        errors.append(ValueError(f"Route {route.uri!r} declares no valid HTTP methods."))
    if route.is_shareable and not {"GET", "HEAD"}.issuperset(methods):
        errors.append(
            ValueError(
                f"Route {route.uri!r} is shareable(), which is for GET pages only, but answers "
                f"{', '.join(methods)}. Register it outside the shareable() group."
            )
        )
    if route.is_shareable and route.is_precognitive:
        errors.append(
            ValueError(
                f"Route {route.uri!r} is both shareable() and precognitive(). Live validation "
                "answers one visitor, so put it on a route of its own."
            )
        )
    try:
        pattern = parse_pattern(route.uri)
    except ValueError as exc:
        errors.append(exc)
        return None, errors
    if errors:
        return None, errors
    constraints = dict(route.route_constraints)
    param_types: dict[str, str] = {}
    for seg in pattern.segments:
        if seg.param_type:
            param_types[seg.value] = seg.param_type
            if seg.value not in constraints and seg.param_type in PARAM_TYPE_PATTERNS:
                from karu.routing.group import _to_constraint_fn

                constraints[seg.value] = _to_constraint_fn(PARAM_TYPE_PATTERNS[seg.param_type])
    param_types.update(route.route_param_types)
    compiled = CompiledRoute(
        methods=methods,
        pattern=pattern,
        handler=route.handler,
        name=route.route_name,
        domain=route.route_domain.strip().lower(),
        stack=route.route_stack,
        middleware=(*route.group_middleware, *route.route_middleware),
        without_middleware=route.route_without,
        limits=route.route_limits,
        timeout=route.route_timeout,
        constraints=constraints,
        json_only=route.is_json_only,
        variants=expand_optional_segments(pattern),
        specificity=specificity_key(pattern),
        precognitive=route.is_precognitive,
        shareable=route.is_shareable,
        error_views=route.error_views,
        openapi=route.route_openapi,
        param_types=param_types,
    )
    return compiled, []


def validate_routes(
    routes: Sequence[Route],
    *,
    health_path: str | None = "/up",
    ready_path: str | None = None,
) -> tuple[list[CompiledRoute], list[ValueError]]:
    """Compile routes and aggregate ALL boot-time errors without stopping at the first."""
    compiled: list[CompiledRoute] = []
    errors: list[ValueError] = []
    seen_names: dict[str, CompiledRoute] = {}
    reserved: list[tuple[str, str, tuple[str, ...]]] = []
    for label, raw_path in (("health check", health_path), ("readiness probe", ready_path)):
        if raw_path:
            norm = normalize_uri(raw_path)
            parts = () if norm == "/" else tuple(norm[1:].split("/"))
            reserved.append((label, norm, parts))
    if len(reserved) == 2 and reserved[0][1] == reserved[1][1]:
        errors.append(
            ValueError(
                f"Readiness probe path {reserved[1][1]!r} collides with health check "
                f"path {reserved[0][1]!r}."
            )
        )

    for route in routes:
        item, item_errors = _compile_single(route)
        errors.extend(item_errors)
        if item is None:
            continue
        compiled.append(item)

        if item.name:
            if item.name in seen_names:
                prev = seen_names[item.name]
                errors.append(
                    ValueError(
                        f"Duplicate route name {item.name!r} for {item.pattern.raw!r} "
                        f"(already registered for {prev.pattern.raw!r})."
                    )
                )
            else:
                seen_names[item.name] = item

        if reserved and any(m in ("GET", "HEAD") for m in item.methods):
            for label, norm, parts in reserved:
                for variant in item.variants:
                    # A route with parameters may cover the path: the probe is static, so it wins.
                    is_static = all(segment.kind == "static" for segment in variant)
                    if is_static and match_segments(variant, parts) is not None:
                        errors.append(
                            ValueError(
                                f"Route {item.pattern.raw!r} collides with {label} path {norm!r}."
                            )
                        )
                        break

    conflict_index = ConflictTrie()
    conflict_pairs: list[tuple[int, int, list[str]]] = []
    for i, second in enumerate(compiled):
        for j in sorted(conflict_index.candidates(second.domain, second.variants)):
            first = compiled[j]
            shared_methods = sorted(set(first.methods) & set(second.methods))
            if shared_methods and patterns_conflict(
                first.pattern, second.pattern, first.constraints, second.constraints
            ):
                conflict_pairs.append((j, i, shared_methods))
        conflict_index.insert(second.domain, second.variants, i)

    conflict_pairs.sort()
    for j, i, shared_methods in conflict_pairs:
        first, second = compiled[j], compiled[i]
        errors.append(
            ValueError(
                f"Conflicting routes for [{', '.join(shared_methods)}]: "
                f"{_described(first)} and {_described(second)}."
            )
        )

    return compiled, errors


def _described(route: CompiledRoute) -> str:
    """The route as an error names it: its path, then its handler and name."""
    fn = route.handler
    where = getattr(fn, "__module__", None) or type(fn).__module__
    what = getattr(fn, "__qualname__", None) or type(fn).__qualname__
    named = f", named {route.name!r}" if route.name else ""
    return f"{route.pattern.raw!r} ({where}.{what}{named})"


def _domain_matches(route_domain: str, hostname: str) -> bool:
    if not route_domain:
        return True
    if not hostname:
        return False
    return match_host(route_domain, hostname)


def _match_route(route: CompiledRoute, path_parts: tuple[str, ...]) -> dict[str, str] | None:
    for variant in route.variants:
        params = match_segments(variant, path_parts, route.constraints)
        if params is not None:
            return params
    return None


class Fallback(NamedTuple):
    """The handler for unmatched addresses, and what runs before it."""

    handler: Handler
    stack: str | None = None
    """The middleware stack of the group it was registered in, or None outside a group."""
    middleware: tuple[Any, ...] = ()
    without: tuple[Any, ...] = ()


def _http_methods(route: CompiledRoute) -> tuple[str, ...]:
    return tuple(m for m in route.methods if m != WEBSOCKET_METHOD)


def _index_static(ordered: Sequence[CompiledRoute]) -> dict[tuple[str, str], CompiledRoute]:
    """Return the routes that match a path without parameters, by method and path.

    Such a route comes before all others that match the path, except those of a domain, so an app
    with a domain route gets no index.
    """
    if any(route.domain for route in ordered):
        return {}
    index: dict[tuple[str, str], CompiledRoute] = {}
    for route in ordered:
        for variant in route.variants:
            if all(segment.kind == "static" for segment in variant):
                path = "/" + "/".join(segment.value for segment in variant)
                for method in route.methods:
                    index.setdefault((method, path), route)
    return index


class CompiledRouter:
    """Specificity-ordered route matcher and reverse URL resolver."""

    def __init__(
        self,
        routes: Sequence[CompiledRoute],
        *,
        fallback: Fallback | Handler | None = None,
    ) -> None:
        ordered = sorted(
            routes,
            key=lambda route: (
                1 if route.domain else 0,
                1 if route.domain and "*" not in route.domain else 0,
                route.specificity,
            ),
            reverse=True,
        )
        self._routes: tuple[CompiledRoute, ...] = tuple(ordered)
        self._static = _index_static(ordered)
        http_entries = [
            (idx, r, methods) for idx, r in enumerate(ordered) if (methods := _http_methods(r))
        ]
        ws_entries = [
            (idx, r, (WEBSOCKET_METHOD,))
            for idx, r in enumerate(ordered)
            if WEBSOCKET_METHOD in r.methods
        ]
        self._http_trie = MatchTrie(http_entries)
        self._ws_trie = MatchTrie(ws_entries)
        self._named: dict[str, CompiledRoute] = {r.name: r for r in ordered if r.name}
        if fallback is not None and not isinstance(fallback, Fallback):
            fallback = Fallback(fallback)
        self._fallback: Fallback | None = fallback
        self._url_generator = Generator("", route_resolver=self.resolve)

    @property
    def routes(self) -> tuple[CompiledRoute, ...]:
        return self._routes

    @property
    def fallback_handler(self) -> Handler | None:
        return self._fallback.handler if self._fallback is not None else None

    @property
    def fallback(self) -> Fallback | None:
        return self._fallback

    def table(self, *, middleware: Any = None) -> list[RouteTableEntry]:
        """Return structured route table entries suitable for `route:list`."""
        return build_route_table(self._routes, middleware=middleware)

    def resolve(self, name: str) -> CompiledPattern | None:
        route = self._named.get(name)
        return route.pattern if route is not None else None

    def resolve_named(self, name: str) -> ResolvedRoute | None:
        route = self._named.get(name)
        return ResolvedRoute(route.pattern, route.domain or None) if route is not None else None

    def url_for(self, name: str, *params: Any, **named: Any) -> str:
        """Render a relative URL for a named route (supports RouteKeyable in any order)."""
        return self._url_generator.route(name, *params, **named)

    def match(self, method: str, path: str, host: str = "") -> MatchResult:
        """Match an incoming HTTP request by domain, path specificity, and method."""
        req_method = method.strip().upper()
        norm_path = normalize_path(path)
        found = self._static.get((req_method, norm_path))
        if found is not None:
            return MatchResult(kind="match", route=found)
        path_parts = () if norm_path == "/" else tuple(norm_path[1:].split("/"))
        if host:
            from karu.web.form import extract_hostname

            hostname = extract_hostname(host.strip())
        else:
            hostname = ""
        is_ws = req_method == WEBSOCKET_METHOD
        allowed: set[str] = set()

        trie = self._ws_trie if is_ws else self._http_trie
        for _, route, route_allowed in trie.candidates(path_parts):
            if not _domain_matches(route.domain, hostname):
                continue
            params = _match_route(route, path_parts)
            if params is None:
                continue
            if req_method in route_allowed:
                return MatchResult(kind="match", route=route, params=params)
            allowed.update(route_allowed)

        if allowed:
            if req_method == "OPTIONS":
                allowed.add("OPTIONS")
                return MatchResult(kind="options", allow=tuple(sorted(allowed)))
            return MatchResult(kind="method_not_allowed", allow=tuple(sorted(allowed)))

        if req_method in ("GET", "HEAD") and self._fallback is not None:
            return MatchResult(kind="fallback")
        return MatchResult(kind="not_found")


def compile_router(
    routes: Sequence[Route],
    *,
    fallback: Fallback | Handler | None = None,
    health_path: str | None = "/up",
    ready_path: str | None = None,
) -> CompiledRouter:
    """Validate and compile routes, raising StartupError aggregating all boot errors."""
    compiled, errors = validate_routes(routes, health_path=health_path, ready_path=ready_path)
    if errors:
        raise StartupError(errors)
    return CompiledRouter(compiled, fallback=fallback)
