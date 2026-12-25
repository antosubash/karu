"""Explicit Karu Router compiling into a specificity-ordered CompiledRouter."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Self

from karu._internal.asyncfn import guard_lambda, require_async_callable
from karu._internal.callables import call_with_accepted
from karu._internal.routepattern import WEBSOCKET_METHOD, normalize_uri
from karu.middleware.base import exclude_middleware
from karu.routing.group import Constraint, GroupScope, Handler, Route, RouteGroup, join_prefix
from karu.routing.matcher import CompiledRouter, Fallback, compile_router
from karu.routing.resource import register_resource, register_singleton
from karu.web.body import Limits
from karu.web.request import Request
from karu.web.response import Response
from karu.web.response import redirect as redirect_response

_ALL_METHODS: tuple[str, ...] = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")

__all__ = ["Constraint", "Handler", "Route", "RouteGroup", "Router"]


class Router:
    """Explicit Karu route registry compiling into a conflict-checked CompiledRouter."""

    def __init__(self, *, stack: str = "web") -> None:
        self._default_stack = stack
        self._routes: list[Route] = []
        self._fallback: Fallback | None = None
        self._scopes: list[GroupScope] = []

    @property
    def routes(self) -> tuple[Route, ...]:
        return tuple(self._routes)

    def _run_group(self, scope: GroupScope, fn: Callable[..., Any]) -> Self:
        self._scopes.append(scope)
        try:
            call_with_accepted(fn, self)
        finally:
            self._scopes.pop()
        return self

    def _add(self, methods: Sequence[str], uri: str, handler: Handler) -> Route:
        prefix = name_prefix = domain = error_views = ""
        stack = self._default_stack
        mw: tuple[Any, ...] = ()
        without: list[Any] = []
        limits: Limits | None = None
        timeout: float | None = None
        constraints: dict[str, Callable[[str], bool]] = {}
        json_only: bool | None = None
        precognitive = shareable = False

        for scope in self._scopes:
            if scope.prefix:
                prefix = join_prefix(prefix, scope.prefix)
            if scope.name_prefix:
                name_prefix += scope.name_prefix
            if scope.domain:
                domain = scope.domain
            if scope.stack is not None:
                stack = scope.stack
            mw = (*exclude_middleware(mw, scope.without), *scope.middleware)
            without.extend(scope.without)
            if scope.limits is not None:
                limits = scope.limits
            if scope.timeout is not None:
                timeout = scope.timeout
            if scope.constraints:
                constraints.update(scope.constraints)
            if scope.json_only is not None:
                json_only = scope.json_only
            if scope.precognitive is not None:
                precognitive = scope.precognitive
            if scope.shareable is not None:
                shareable = scope.shareable
            error_views = scope.error_views or error_views

        where = f"{'/'.join(methods)} {uri}"
        kind = "WebSocket handler" if WEBSOCKET_METHOD in methods else "route handler"
        require_async_callable(handler, kind=kind, where=where)
        handler = guard_lambda(handler, kind=kind)
        route = Route(
            methods=tuple(m.upper() for m in methods),
            uri=normalize_uri(join_prefix(prefix, uri)),
            handler=handler,
            route_domain=domain,
            route_stack=stack,
            group_middleware=mw,
            route_without=tuple(without),
            route_limits=limits,
            route_timeout=timeout,
            route_constraints=constraints,
            is_json_only=json_only,
            is_precognitive=precognitive,
            is_shareable=shareable,
            error_views=error_views,
            _name_prefix=name_prefix,
        )
        self._routes.append(route)
        return route

    def match(self, methods: Sequence[str], uri: str, handler: Handler) -> Route:
        return self._add(methods, uri, handler)

    def get(self, uri: str, handler: Handler) -> Route:
        return self._add(("GET", "HEAD"), uri, handler)

    def post(self, uri: str, handler: Handler) -> Route:
        return self._add(("POST",), uri, handler)

    def put(self, uri: str, handler: Handler) -> Route:
        return self._add(("PUT",), uri, handler)

    def patch(self, uri: str, handler: Handler) -> Route:
        return self._add(("PATCH",), uri, handler)

    def delete(self, uri: str, handler: Handler) -> Route:
        return self._add(("DELETE",), uri, handler)

    def options(self, uri: str, handler: Handler) -> Route:
        return self._add(("OPTIONS",), uri, handler)

    def any(self, uri: str, handler: Handler) -> Route:
        return self._add(_ALL_METHODS, uri, handler)

    def websocket(self, uri: str, handler: Any) -> Route:
        """Register an ASGI WebSocket route matched under the synthetic WEBSOCKET method."""
        return self._add((WEBSOCKET_METHOD,), uri, handler)

    def redirect(self, uri: str, target: str, *, status: int = 302) -> Route:
        async def _redirect_handler(_r: Request) -> Response:
            return redirect_response(target, status=status)

        return self.get(uri, _redirect_handler)

    def permanent_redirect(self, uri: str, target: str) -> Route:
        return self.redirect(uri, target, status=301)

    def view(self, uri: str, template: str, data: Mapping[str, Any] | None = None) -> Route:
        """Register a GET/HEAD route that renders a named Jinja2 view template."""
        payload = dict(data) if data is not None else None

        async def _view_handler(request: Request) -> Response:
            return request.app.views.view(template, payload)

        return self.get(uri, _view_handler)

    def inertia(
        self,
        uri: str,
        component: str,
        props: Mapping[str, Any] | None = None,
    ) -> Route:
        """Register a GET/HEAD route that renders an Inertia component."""
        payload = dict(props) if props is not None else None

        async def _inertia_handler(request: Request) -> Response:
            return await request.app.inertia.render(request, component, payload)

        return self.get(uri, _inertia_handler)

    def fallback(self, handler: Handler) -> Self:
        """Register a GET/HEAD-only fallback handler invoked when no route matches.

        Inside a group, it runs behind the group's stack and middleware, so it has the session,
        the user and the language. API paths and asset requests then get a plain 404 without
        calling the handler, so that nothing runs without the group's access checks.
        """
        require_async_callable(handler, kind="fallback handler", where="fallback")
        stack: str | None = None
        mw: tuple[Any, ...] = ()
        without: list[Any] = []
        default = self._default_stack
        for scope in self._scopes:
            if scope.implicit:
                default = scope.stack or default
                continue
            unusable = (
                scope.prefix, scope.domain, scope.constraints, scope.limits,
                scope.timeout is not None, scope.json_only is not None,
                scope.precognitive is not None, scope.error_views,
            )  # fmt: skip
            if any(unusable):
                raise ValueError(
                    "fallback() answers every unmatched address, so it can only be in a group "
                    "that sets middleware, a stack or a name."
                )
            stack = stack or default
            if scope.stack is not None:
                stack = scope.stack
            mw = (*exclude_middleware(mw, scope.without), *scope.middleware)
            without.extend(scope.without)
        self._fallback = Fallback(handler, stack, mw, tuple(without))
        return self

    def prefix(self, value: str) -> RouteGroup:
        return RouteGroup(self).prefix(value)

    def name(self, value: str) -> RouteGroup:
        return RouteGroup(self).name(value)

    def domain(self, value: str) -> RouteGroup:
        return RouteGroup(self).domain(value)

    def stack(self, value: str) -> RouteGroup:
        return RouteGroup(self).stack(value)

    def middleware(self, *items: Any) -> RouteGroup:
        return RouteGroup(self).middleware(*items)

    def without(self, *items: Any) -> RouteGroup:
        return RouteGroup(self).without(*items)

    def limits(self, value: Limits) -> RouteGroup:
        return RouteGroup(self).limits(value)

    def timeout(self, seconds: float) -> RouteGroup:
        return RouteGroup(self).timeout(seconds)

    def where(self, param: str, constraint: Constraint) -> RouteGroup:
        return RouteGroup(self).where(param, constraint)

    def json_only(self, flag: bool = True) -> RouteGroup:
        return RouteGroup(self).json_only(flag)

    def error_views(self, namespace: str) -> RouteGroup:
        return RouteGroup(self).error_views(namespace)

    def precognitive(self, flag: bool = True) -> RouteGroup:
        return RouteGroup(self).precognitive(flag)

    def shareable(self, flag: bool = True) -> RouteGroup:
        return RouteGroup(self).shareable(flag)

    def resource(
        self,
        name: str,
        target: Any,
        *,
        only: Sequence[str] | None = None,
        except_: Sequence[str] | None = None,
        middleware: Sequence[Any] | Mapping[str, Any] | None = None,
        parameter: str | Mapping[str, str] | None = None,
    ) -> list[Route]:
        return register_resource(
            self,
            name,
            target,
            only=only,
            except_=except_,
            middleware=middleware,
            parameter=parameter,
        )

    def singleton(
        self,
        name: str,
        target: Any,
        *,
        only: Sequence[str] | None = None,
        except_: Sequence[str] | None = None,
        middleware: Sequence[Any] | Mapping[str, Any] | None = None,
        parameter: str | Mapping[str, str] | None = None,
    ) -> list[Route]:
        return register_singleton(
            self,
            name,
            target,
            only=only,
            except_=except_,
            middleware=middleware,
            parameter=parameter,
        )

    def compile(self, *, health_path: str | None = "/up") -> CompiledRouter:
        """Validate all routes and compile into a specificity-ordered CompiledRouter."""
        return compile_router(self._routes, fallback=self._fallback, health_path=health_path)
