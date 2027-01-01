"""Pure ASGI 3.0 HTTP kernel owning lifespan, proxy resolution, UnitScope, and streaming."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.errors import (
    MethodNotAllowedError,
    NotFoundError,
    RequestTimeoutError,
)
from karu._internal.protocols import NoOpTracer
from karu._internal.routepattern import WEBSOCKET_METHOD, normalize_path, normalize_uri
from karu._internal.scope import enter_unit, set_log_attrs
from karu._internal.security_log import LogLimit
from karu.brand.css import THEME_CSS_PATH
from karu.brand.kolam import KOLAM_PATH
from karu.metrics.collectors import record_http_finish, record_http_start
from karu.middleware.base import Middleware, MiddlewareStacks, Next, as_middleware, chain
from karu.routing.matcher import CompiledRoute, CompiledRouter, Fallback
from karu.tracing.context import parse_traceparent, set_trace_context
from karu.web._exchange import HttpExchange, KernelSettings, compile_global_pipeline
from karu.web._handler_guard import check_unawaited, guard_handler
from karu.web._readiness import probe_response
from karu.web._shareable import hide_visitor
from karu.web.asgi import (
    extract_http_headers,
    handle_lifespan,
    log_access,
    resolve_proxy_context,
    resolve_reporter,
    resolve_tracer,
)
from karu.web.body import ASGIReceive, BoundedReceive
from karu.web.errors import Errors
from karu.web.proxy import Proxies, parse_proxies
from karu.web.request import Request
from karu.web.response import Response, no_content
from karu.web.send import ASGISend, send_buffered
from karu.web.websocket import handle_websocket

__all__ = ["Kernel"]


# What the app serves for its brand, and the attribute of ``App`` that holds each file.
_BRAND_FILES = {THEME_CSS_PATH: "theme_stylesheet", KOLAM_PATH: "kolam"}


class Kernel:
    """Pure ASGI 3.0 HTTP kernel with zero Starlette middleware or router coupling."""

    def __init__(
        self,
        app: Any,
        router: CompiledRouter,
        middleware: MiddlewareStacks,
        *,
        proxies: Proxies | None = None,
        errors: Errors | None = None,
        health_path: str | None = "/up",
        ready_path: str | None = None,
        api_prefix: str | None = "/api",
        lifespan_startup: Callable[[], Awaitable[None]] | None = None,
        lifespan_shutdown: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._app, self._router, self._middleware = app, router, middleware
        cfg = getattr(app, "config", None)
        if proxies is not None:
            self._proxies = proxies
        elif cfg is not None:
            self._proxies = parse_proxies(*cfg.server.trusted_proxies).with_headers(
                *cfg.server.trusted_headers
            )
        else:
            self._proxies = Proxies()
        self._errors = errors
        self._handlers: dict[int, tuple[tuple[Middleware, ...], Next]] = {}
        self._origin_warnings = LogLimit()
        self._health_path = normalize_uri(health_path) if health_path else None
        self._ready_path = normalize_uri(ready_path) if ready_path else None
        self._api_prefix = api_prefix
        norm_api = normalize_uri(api_prefix) if api_prefix else ""
        self._api_prefix_norm = "" if norm_api in ("", "/") else norm_api
        self._api_prefix_slash = f"{self._api_prefix_norm}/" if self._api_prefix_norm else ""
        self._cached_cfg: Any = None
        self._cached_settings: KernelSettings | None = None
        self._cached_global_stack: tuple[Middleware, ...] | None = None
        self._cached_global_pipeline: Next | None = None
        self._lifespan_startup, self._lifespan_shutdown = lifespan_startup, lifespan_shutdown

    def _global_pipeline(self) -> Next:
        stack = self._middleware.global_.items()
        if stack != self._cached_global_stack or self._cached_global_pipeline is None:
            self._cached_global_stack = stack
            self._cached_global_pipeline = compile_global_pipeline(self._dispatch_route, stack)
        return self._cached_global_pipeline

    def _limits_and_env(self) -> KernelSettings:
        cfg = getattr(self._app, "config", None)
        if cfg is None:
            return KernelSettings()
        if cfg is self._cached_cfg and self._cached_settings is not None:
            return self._cached_settings
        srv, app_cfg = cfg.server, cfg.app
        access_level = str(getattr(getattr(cfg, "log", None), "access_level", ""))
        tracing_cfg = getattr(cfg, "tracing", None)
        ignore_incoming = bool(getattr(tracing_cfg, "ignore_incoming_headers", False))
        settings = KernelSettings(
            srv.max_body_bytes,
            srv.max_upload_bytes,
            srv.body_timeout,
            bool(app_cfg.debug),
            str(app_cfg.env),
            access_level,
            ignore_incoming,
        )
        self._cached_cfg = cfg
        self._cached_settings = settings
        return settings

    def _stack_for(self, route: CompiledRoute) -> tuple[Middleware, ...]:
        base = self._middleware.for_name(route.stack).without(route.without_middleware)
        return (*base, *map(as_middleware, route.middleware)) if route.middleware else base

    def _handler_for(self, route: CompiledRoute) -> Next:
        """Return the route's handler inside its middleware, which is put together only once."""
        stack = self._middleware.for_name(route.stack).items()
        known = self._handlers.get(id(route))  # the router keeps its routes, so ids stay unique
        if known is not None and known[0] == stack:
            return known[1]
        handler = chain(self._stack_for(route), guard_handler(route.handler))
        self._handlers[id(route)] = (stack, handler)
        return handler

    def _is_api(self, path: str) -> bool:
        return bool(
            self._api_prefix_norm
            and (path == self._api_prefix_norm or path.startswith(self._api_prefix_slash))
        )

    def _is_page(self, request: Request) -> bool:
        if self._is_api(request.path):
            return False
        if request.headers.get("sec-fetch-dest", "") in ("image", "script", "style", "font"):
            return False
        accept = request.headers.get("accept", "").lower()
        return request.is_inertia or "text/html" in accept or accept in ("", "*/*")

    async def _run_fallback(self, request: Request, fallback: Fallback) -> Response:
        handler = guard_handler(fallback.handler)
        if fallback.stack is not None:
            # In the web stack only pages run the group: an unknown API address must not start a
            # session, and a missing asset must not use up the messages flashed for the next
            # page. The others don't reach the handler either, which would then lack the group's
            # access checks.
            if fallback.stack == "web" and not self._is_page(request):
                raise NotFoundError()
            base = self._middleware.for_name(fallback.stack).without(fallback.without)
            handler = chain((*base, *map(as_middleware, fallback.middleware)), handler)
        resp = await handler(request)
        check_unawaited(request)
        return resp

    async def _dispatch_route(self, request: Request) -> Response:
        if request.method.strip() == WEBSOCKET_METHOD:
            # The router's own name for WebSocket routes. An HTTP client that sends it as its method
            # would reach their handlers without the checks of a WebSocket.
            raise NotFoundError()
        match = self._router.match(request.method, request.path, request.hostname)
        brand_file = _BRAND_FILES.get(request.path)
        if brand_file is not None and request.method in ("GET", "HEAD"):
            exact = (
                match.kind == "match"
                and match.route is not None
                and match.route.pattern.raw == request.path
            )
            if not exact:
                served = getattr(self._app, brand_file, None)
                if served is not None:
                    request.set_route_info(name="", pattern=request.path, path_params={})
                    request.same_for_everyone()
                    return served.serve_response(version=request.query_params.get("v", ""))
        if match.kind == "options":
            return no_content(headers={"Allow": ", ".join(match.allow)}).with_status(200)
        if match.kind == "method_not_allowed":
            raise MethodNotAllowedError(match.allow)
        if match.kind == "fallback":
            fallback = self._router.fallback
            if fallback is None:
                raise NotFoundError()
            return await self._run_fallback(request, fallback)
        if match.kind == "not_found" or match.route is None:
            raise NotFoundError()

        route = match.route
        request.set_route_info(
            name=route.name,
            pattern=route.pattern.raw,
            domain=route.domain,
            path_params=match.params,
            limits=route.limits,
            json_only=route.json_only,
            precognitive=route.precognitive,
            error_views=route.error_views,
        )
        if route.shareable:
            hide_visitor(request)
        handler = self._handler_for(route)
        if route.timeout is not None and route.timeout > 0:
            deadline = asyncio.timeout(route.timeout)
            try:
                async with deadline:
                    resp = await handler(request)
            except TimeoutError as exc:
                if not deadline.expired():
                    raise  # the handler's own TimeoutError, e.g. from a database call
                raise RequestTimeoutError("Request handler timed out.") from exc
        else:
            resp = await handler(request)
        check_unawaited(request)  # an un-awaited authorize() in route middleware fails closed too
        return resp

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: ASGIReceive,
        send: ASGISend,
    ) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            options = getattr(self._app, "options", None)
            await handle_lifespan(
                receive,
                send,
                self._lifespan_startup,
                self._lifespan_shutdown,
                secret_keys=getattr(options, "log_secret_keys", ()),
            )
            return
        if scope_type == "websocket":
            await handle_websocket(self, scope, receive, send)
            return
        if scope_type != "http":
            return

        method = str(scope.get("method", "GET")).upper()
        path = normalize_path(str(scope.get("path", "/")))
        probe = await probe_response(
            self._app, method, path, health=self._health_path, ready=self._ready_path
        )
        if probe is not None:
            await send_buffered(send, probe, head_request=(method == "HEAD"))
            return

        await self._handle_http(scope, receive, send, path)

    async def _handle_http(
        self, scope: dict[str, Any], receive: ASGIReceive, send: ASGISend, path: str
    ) -> None:
        settings = self._limits_and_env()
        headers, ip, is_secure, host = resolve_proxy_context(self._proxies, scope)
        request_id, is_upload, content_length, raw_traceparent = extract_http_headers(
            headers, ignore_incoming=settings.ignore_incoming_headers
        )
        bounded = BoundedReceive(
            receive,
            max_bytes=settings.max_upload if is_upload else settings.max_body,
            body_timeout=settings.body_timeout,
            content_length=content_length,
        )
        req = Request(
            scope, bounded, headers=headers, ip=ip, is_secure=is_secure,
            host=host, app=self._app, path=path, request_id=request_id,
            json_only=self._is_api(path),
        )  # fmt: skip
        reporter = resolve_reporter(self._app)
        tracer = resolve_tracer(self._app)
        incoming_trace = None if raw_traceparent is None else parse_traceparent(raw_traceparent)
        status = 500
        started = time.perf_counter()
        duration_s: float | None = None
        in_flight_tracked = record_http_start(self._app)

        def _finish_metrics() -> float:
            """Record the metrics once and return the request's duration."""
            nonlocal duration_s
            if duration_s is None:
                duration_s = time.perf_counter() - started
                record_http_finish(
                    self._app,
                    method=req.method,
                    route_pattern=req.route_pattern,
                    status=status,
                    duration_seconds=duration_s,
                    decrement_in_flight=in_flight_tracked,
                )
            return duration_s

        try:
            async with enter_unit(self._app, request=req, reporter=reporter) as unit:
                if incoming_trace is not None:
                    set_trace_context(incoming_trace)
                set_log_attrs(
                    (("request_id", request_id), ("method", req.method), ("path", req.path))
                )
                stop_event = getattr(self._app, "stop_event", None)
                pipeline = self._global_pipeline()
                if type(tracer) is NoOpTracer:
                    exchange = HttpExchange(
                        req,
                        receive,
                        send,
                        bounded,
                        settings=settings,
                        errors=self._errors,
                        unit=unit,
                        span=NoOpTracer._SPAN,
                        reporter=reporter,
                        stop_event=stop_event,
                    )
                    status = await exchange.run(self._dispatch_route, (), pipeline=pipeline)
                    duration_ms = _finish_metrics() * 1000.0
                    if req._after_response or req._background_tasks:
                        await exchange.run_hooks()
                else:
                    async with tracer.start_span(
                        "http.request", {"http.request.method": req.method}
                    ) as span:
                        exchange = HttpExchange(
                            req,
                            receive,
                            send,
                            bounded,
                            settings=settings,
                            errors=self._errors,
                            unit=unit,
                            span=span,
                            reporter=reporter,
                            stop_event=stop_event,
                        )
                        status = await exchange.run(self._dispatch_route, (), pipeline=pipeline)
                        span.set_attribute("http.route", req.route_pattern or "unmatched")
                        span.set_attribute("http.response.status_code", status)
                        if status >= 500 and not exchange.error_recorded:
                            set_error = getattr(span, "set_error", None)
                            if callable(set_error):
                                set_error(f"HTTP {status}")
                        duration_ms = _finish_metrics() * 1000.0
                        if req._after_response or req._background_tasks:
                            await exchange.run_hooks()
                log_access(
                    self._app, req, status, duration_ms, request_id,
                    access_level=settings.access_level,
                )  # fmt: skip
            if exchange.broken_off is not None:
                raise exchange.broken_off  # the server then closes the unfinished response
        finally:
            _finish_metrics()
            if req._form_data is not None:
                await req.close()
