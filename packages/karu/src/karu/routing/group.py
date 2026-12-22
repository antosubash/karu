"""Route definition and fluent scoped group builder."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Self

from karu._internal.routepattern import PARAM_TYPE_PATTERNS
from karu.web.body import Limits
from karu.web.request import Request
from karu.web.response import Response

if TYPE_CHECKING:
    from karu.openapi.config import OpenAPIMeta
    from karu.routing.router import Router

type Handler = Callable[[Request], Awaitable[Response]]
type Constraint = str | re.Pattern[str] | Callable[[str], bool]

__all__ = ["Constraint", "GroupScope", "Handler", "Route", "RouteGroup", "join_prefix"]


def _to_constraint_fn(constraint: Constraint) -> Callable[[str], bool]:
    if isinstance(constraint, str):
        compiled = re.compile(constraint)
        return lambda val: compiled.fullmatch(val) is not None
    if isinstance(constraint, re.Pattern):
        compiled = constraint
        return lambda val: compiled.fullmatch(val) is not None
    return constraint


def join_prefix(prefix: str, uri: str) -> str:
    """Join two URL path segments cleanly with a single leading slash."""
    clean_prefix = prefix.strip().strip("/")
    clean_uri = uri.strip().strip("/")
    if not clean_prefix and not clean_uri:
        return "/"
    if not clean_prefix:
        return "/" + clean_uri
    if not clean_uri:
        return "/" + clean_prefix
    return f"/{clean_prefix}/{clean_uri}"


@dataclass(slots=True)
class Route:
    """Mutable fluent route registration record compiled into CompiledRoute at boot."""

    methods: tuple[str, ...]
    uri: str
    handler: Handler
    route_name: str = ""
    route_domain: str = ""
    route_stack: str = "web"
    route_middleware: tuple[Any, ...] = ()
    route_without: tuple[Any, ...] = ()
    route_limits: Limits | None = None
    route_timeout: float | None = None
    route_constraints: dict[str, Callable[[str], bool]] = field(default_factory=dict)
    route_param_types: dict[str, str] = field(default_factory=dict)
    route_openapi: OpenAPIMeta | None = None
    is_json_only: bool = False
    is_precognitive: bool = False
    _name_prefix: str = ""

    def name(self, value: str) -> Self:
        self.route_name = f"{self._name_prefix}{value}" if self._name_prefix else value
        return self

    def domain(self, value: str) -> Self:
        self.route_domain = value.strip().lower()
        return self

    def stack(self, value: str) -> Self:
        self.route_stack = value
        return self

    def middleware(self, *items: Any) -> Self:
        self.route_middleware = (*self.route_middleware, *items)
        return self

    def without(self, *items: Any) -> Self:
        self.route_without = (*self.route_without, *items)
        return self

    def limits(self, value: Limits) -> Self:
        self.route_limits = value
        return self

    def timeout(self, seconds: float) -> Self:
        self.route_timeout = seconds
        return self

    def where(self, param: str, constraint: Constraint) -> Self:
        self.route_constraints[param] = _to_constraint_fn(constraint)
        return self

    def where_number(self, param: str) -> Self:
        self.route_param_types[param] = "int"
        return self.where(param, PARAM_TYPE_PATTERNS["int"])

    def where_alpha(self, param: str) -> Self:
        self.route_param_types[param] = "alpha"
        return self.where(param, PARAM_TYPE_PATTERNS["alpha"])

    def where_uuid(self, param: str) -> Self:
        self.route_param_types[param] = "uuid"
        return self.where(param, PARAM_TYPE_PATTERNS["uuid"])

    def openapi(
        self,
        *,
        summary: str | None = None,
        description: str | None = None,
        tags: Sequence[str] | None = None,
        request_body: Any = None,
        request_content_type: str | None = None,
        response: Any = None,
        response_status: int | None = None,
        responses: Mapping[int | str, Any] | None = None,
        query: Any = None,
        deprecated: bool | None = None,
        operation_id: str | None = None,
        security: Sequence[Mapping[str, Sequence[str]]] | None = None,
        include_in_schema: bool | None = None,
    ) -> Self:
        from karu.openapi.config import build_meta, merge_meta

        meta = build_meta(
            summary=summary,
            description=description,
            tags=tags,
            request_body=request_body,
            request_content_type=request_content_type,
            response=response,
            response_status=response_status,
            responses=responses,
            query=query,
            deprecated=deprecated,
            operation_id=operation_id,
            security=security,
            include_in_schema=include_in_schema,
        )
        self.route_openapi = merge_meta(self.route_openapi, meta)
        return self

    def json_only(self, flag: bool = True) -> Self:
        self.is_json_only = flag
        return self

    def precognitive(self, flag: bool = True) -> Self:
        self.is_precognitive = flag
        return self


@dataclass(slots=True)
class GroupScope:
    """Scoped attributes applied to routes declared inside a .group(fn) block."""

    prefix: str = ""
    name_prefix: str = ""
    domain: str = ""
    stack: str | None = None
    middleware: tuple[Any, ...] = ()
    without: tuple[Any, ...] = ()
    limits: Limits | None = None
    timeout: float | None = None
    constraints: dict[str, Callable[[str], bool]] = field(default_factory=dict)
    json_only: bool | None = None
    precognitive: bool | None = None


class RouteGroup:
    """Immutable-style fluent builder that pushes scoped attributes for .group(fn)."""

    def __init__(self, router: Router, scope: GroupScope | None = None) -> None:
        self._router = router
        self._scope = scope if scope is not None else GroupScope()

    def _clone(self, **changes: Any) -> RouteGroup:
        updated = GroupScope(
            prefix=changes.get("prefix", self._scope.prefix),
            name_prefix=changes.get("name_prefix", self._scope.name_prefix),
            domain=changes.get("domain", self._scope.domain),
            stack=changes.get("stack", self._scope.stack),
            middleware=changes.get("middleware", self._scope.middleware),
            without=changes.get("without", self._scope.without),
            limits=changes.get("limits", self._scope.limits),
            timeout=changes.get("timeout", self._scope.timeout),
            constraints=dict(changes.get("constraints", self._scope.constraints)),
            json_only=changes.get("json_only", self._scope.json_only),
            precognitive=changes.get("precognitive", self._scope.precognitive),
        )
        return RouteGroup(self._router, updated)

    def prefix(self, value: str) -> RouteGroup:
        return self._clone(prefix=join_prefix(self._scope.prefix, value))

    def name(self, value: str) -> RouteGroup:
        return self._clone(name_prefix=self._scope.name_prefix + value)

    def domain(self, value: str) -> RouteGroup:
        return self._clone(domain=value.strip().lower())

    def stack(self, value: str) -> RouteGroup:
        return self._clone(stack=value)

    def middleware(self, *items: Any) -> RouteGroup:
        return self._clone(middleware=(*self._scope.middleware, *items))

    def without(self, *items: Any) -> RouteGroup:
        return self._clone(without=(*self._scope.without, *items))

    def limits(self, value: Limits) -> RouteGroup:
        return self._clone(limits=value)

    def timeout(self, seconds: float) -> RouteGroup:
        return self._clone(timeout=seconds)

    def where(self, param: str, constraint: Constraint) -> RouteGroup:
        constraints = dict(self._scope.constraints)
        constraints[param] = _to_constraint_fn(constraint)
        return self._clone(constraints=constraints)

    def json_only(self, flag: bool = True) -> RouteGroup:
        return self._clone(json_only=flag)

    def precognitive(self, flag: bool = True) -> RouteGroup:
        return self._clone(precognitive=flag)

    def group(self, fn: Callable[..., Any]) -> Router:
        return self._router._run_group(self._scope, fn)

    def _register(self, fn: Callable[[Router], Route]) -> Route:
        created: list[Route] = []
        self._router._run_group(self._scope, lambda r: created.append(fn(r)))
        return created[0]

    def match(self, methods: Sequence[str], uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.match(methods, uri, handler))

    def get(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.get(uri, handler))

    def post(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.post(uri, handler))

    def put(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.put(uri, handler))

    def patch(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.patch(uri, handler))

    def delete(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.delete(uri, handler))

    def options(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.options(uri, handler))

    def any(self, uri: str, handler: Handler) -> Route:
        return self._register(lambda r: r.any(uri, handler))

    def websocket(self, uri: str, handler: Any) -> Route:
        return self._register(lambda r: r.websocket(uri, handler))

    def view(self, uri: str, template: str, data: Mapping[str, Any] | None = None) -> Route:
        return self._register(lambda r: r.view(uri, template, data))

    def inertia(
        self,
        uri: str,
        component: str,
        props: Mapping[str, Any] | None = None,
    ) -> Route:
        return self._register(lambda r: r.inertia(uri, component, props))
