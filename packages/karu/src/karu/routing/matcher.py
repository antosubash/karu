"""Compiled route matcher, boot-time conflict validator, and URL reverse resolver."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from karu._internal.errors import StartupError
from karu._internal.hostpattern import match_host
from karu._internal.routepattern import (
    CompiledPattern,
    Segment,
    match_segments,
    normalize_uri,
    parse_pattern,
    patterns_conflict,
    specificity_key,
)
from karu.urls.generator import Generator, ResolvedRoute
from karu.web.body import Limits
from karu.web.form import extract_hostname

if TYPE_CHECKING:
    from karu.routing.router import Handler, Route

__all__ = [
    "CompiledRoute",
    "CompiledRouter",
    "MatchResult",
    "RouteTableEntry",
    "compile_router",
    "validate_routes",
]


def _expand_variants(pattern: CompiledPattern) -> tuple[tuple[Segment, ...], ...]:
    if not pattern.has_optional:
        return (pattern.segments,)
    first_opt = next(i for i, s in enumerate(pattern.segments) if s.kind == "optional_param")
    variants: list[tuple[Segment, ...]] = []
    for end in range(first_opt, len(pattern.segments) + 1):
        segs = tuple(
            Segment(kind="param", value=s.value) if s.kind == "optional_param" else s
            for s in pattern.segments[:end]
        )
        variants.append(segs)
    return tuple(variants)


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
    json_only: bool
    variants: tuple[tuple[Segment, ...], ...]
    specificity: tuple[int, int, tuple[int, ...], int]
    precognitive: bool = False


@dataclass(frozen=True, slots=True)
class RouteTableEntry:
    """Serializable route summary for CLI `route:list` output."""

    methods: tuple[str, ...]
    uri: str
    name: str
    domain: str
    stack: str
    middleware_count: int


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
    try:
        pattern = parse_pattern(route.uri)
    except ValueError as exc:
        errors.append(exc)
        return None, errors
    if errors:
        return None, errors
    compiled = CompiledRoute(
        methods=methods,
        pattern=pattern,
        handler=route.handler,
        name=route.route_name,
        domain=route.route_domain.strip().lower(),
        stack=route.route_stack,
        middleware=route.route_middleware,
        without_middleware=route.route_without,
        limits=route.route_limits,
        timeout=route.route_timeout,
        constraints=dict(route.route_constraints),
        json_only=route.is_json_only,
        variants=_expand_variants(pattern),
        specificity=specificity_key(pattern),
        precognitive=route.is_precognitive,
    )
    return compiled, []


def validate_routes(
    routes: Sequence[Route],
    *,
    health_path: str | None = "/up",
) -> tuple[list[CompiledRoute], list[ValueError]]:
    """Compile routes and aggregate ALL boot-time errors without stopping at the first."""
    compiled: list[CompiledRoute] = []
    errors: list[ValueError] = []
    seen_names: dict[str, CompiledRoute] = {}
    health_norm = normalize_uri(health_path) if health_path else None
    health_parts: tuple[str, ...] | None = None
    if health_norm is not None:
        health_parts = () if health_norm == "/" else tuple(health_norm[1:].split("/"))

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

        if health_parts is not None and any(m in ("GET", "HEAD") for m in item.methods):
            for variant in item.variants:
                if match_segments(variant, health_parts, item.constraints) is not None:
                    errors.append(
                        ValueError(
                            f"Route {item.pattern.raw!r} collides with health check "
                            f"path {health_norm!r}."
                        )
                    )
                    break

    for i, first in enumerate(compiled):
        for second in compiled[i + 1 :]:
            if first.domain != second.domain:
                continue
            shared_methods = sorted(set(first.methods) & set(second.methods))
            if shared_methods and patterns_conflict(first.pattern, second.pattern):
                errors.append(
                    ValueError(
                        f"Conflicting routes for [{', '.join(shared_methods)}]: "
                        f"{first.pattern.raw!r} and {second.pattern.raw!r}."
                    )
                )

    return compiled, errors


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


class CompiledRouter:
    """Specificity-ordered route matcher and reverse URL resolver."""

    def __init__(
        self,
        routes: Sequence[CompiledRoute],
        *,
        fallback: Handler | None = None,
    ) -> None:
        ordered = sorted(
            routes,
            key=lambda r: (
                1 if r.domain else 0,
                1 if r.domain and "*" not in r.domain else 0,
                r.specificity,
            ),
            reverse=True,
        )
        self._routes: tuple[CompiledRoute, ...] = tuple(ordered)
        self._named: dict[str, CompiledRoute] = {r.name: r for r in ordered if r.name}
        self._fallback = fallback
        self._url_generator = Generator("", route_resolver=self.resolve)

    @property
    def routes(self) -> tuple[CompiledRoute, ...]:
        return self._routes

    @property
    def fallback_handler(self) -> Handler | None:
        return self._fallback

    def table(self) -> list[RouteTableEntry]:
        """Return structured route table entries suitable for `route:list`."""
        return [
            RouteTableEntry(
                methods=r.methods,
                uri=r.pattern.raw,
                name=r.name,
                domain=r.domain,
                stack=r.stack,
                middleware_count=len(r.middleware),
            )
            for r in self._routes
        ]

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
        norm_path = normalize_uri(path)
        path_parts = () if norm_path == "/" else tuple(norm_path[1:].split("/"))
        hostname = extract_hostname(host.strip()) if host else ""
        allowed: set[str] = set()

        for route in self._routes:
            if not _domain_matches(route.domain, hostname):
                continue
            params = _match_route(route, path_parts)
            if params is None:
                continue
            if req_method in route.methods:
                return MatchResult(kind="match", route=route, params=params)
            allowed.update(route.methods)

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
    fallback: Handler | None = None,
    health_path: str | None = "/up",
) -> CompiledRouter:
    """Validate and compile routes, raising StartupError aggregating all boot errors."""
    compiled, errors = validate_routes(routes, health_path=health_path)
    if errors:
        raise StartupError(errors)
    return CompiledRouter(compiled, fallback=fallback)
