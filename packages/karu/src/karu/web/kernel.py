"""Pure ASGI 3.0 HTTP kernel owning lifespan, proxy resolution, UnitScope, and streaming."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from karu._internal.errors import (
    ClientDisconnectedError,
    HttpError,
    MethodNotAllowedError,
    NotFoundError,
    RequestTimeoutError,
)
from karu._internal.protocols import ErrorReporterProtocol
from karu._internal.routepattern import normalize_uri
from karu._internal.scope import (
    UnitScope,
    create_background_context,
    enter_unit,
    get_log_attrs,
    merge_cow_attrs,
    set_log_attrs,
    snapshot_for_finish,
)
from karu.metrics.collectors import record_http_finish, record_http_start
from karu.middleware.base import MiddlewareStacks, compose
from karu.routing.matcher import CompiledRoute, CompiledRouter
from karu.tracing.context import parse_traceparent, set_trace_context
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web._handler_guard import check_unawaited, guard_handler
from karu.web._readiness import build_readiness_response
from karu.web.asgi import (
    ensure_security_headers,
    handle_lifespan,
    is_api_path,
    log_access,
    parse_content_length,
    resolve_proxy_context,
    resolve_reporter,
    resolve_request_id,
    resolve_tracer,
    run_hook,
)
from karu.web.body import ASGIReceive, BoundedReceive
from karu.web.errors import Errors, handle_error
from karu.web.proxy import Proxies, parse_proxies
from karu.web.reasons import apply_reason
from karu.web.request import Request
from karu.web.response import Response, no_content, text
from karu.web.send import ASGISend, send_buffered, send_file, send_stream
from karu.web.websocket import handle_websocket

__all__ = ["Kernel"]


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
            self._proxies = parse_proxies(*cfg.server.trusted_proxies)
        else:
            self._proxies = Proxies()
        self._errors = errors
        self._health_path = normalize_uri(health_path) if health_path else None
        self._ready_path = normalize_uri(ready_path) if ready_path else None
        self._api_prefix = api_prefix
        self._lifespan_startup, self._lifespan_shutdown = lifespan_startup, lifespan_shutdown

    def _limits_and_env(self) -> tuple[int, int, float, bool, str, str]:
        cfg = getattr(self._app, "config", None)
        if cfg is None:
            return (10 * 1024 * 1024, 50 * 1024 * 1024, 60.0, False, "production", "")
        srv, app_cfg = cfg.server, cfg.app
        access_level = str(getattr(getattr(cfg, "log", None), "access_level", ""))
        return (
            srv.max_body_bytes,
            srv.max_upload_bytes,
            srv.body_timeout,
            bool(app_cfg.debug),
            str(app_cfg.env),
            access_level,
        )

    def _stack_for(self, route: CompiledRoute) -> tuple[Any, ...]:
        base = self._middleware.for_name(route.stack).without(route.without_middleware)
        return (*base, *route.middleware) if route.middleware else base

    async def _dispatch_route(self, request: Request) -> Response:
        match = self._router.match(request.method, request.path, request.hostname)
        if match.kind == "options":
            return no_content(headers={"Allow": ", ".join(match.allow)}).with_status(200)
        if match.kind == "method_not_allowed":
            raise MethodNotAllowedError(match.allow)
        if match.kind == "fallback":
            fallback = self._router.fallback_handler
            if fallback is not None:
                return await guard_handler(fallback)(request)
            raise NotFoundError()
        if match.kind == "not_found" or match.route is None:
            raise NotFoundError()

        route = match.route
        request.set_route_info(
            name=route.name,
            pattern=route.pattern.raw,
            path_params=match.params,
            limits=route.limits,
            json_only=route.json_only,
            precognitive=route.precognitive,
        )
        chain = compose(self._stack_for(route), guard_handler(route.handler))
        if route.timeout is not None and route.timeout > 0:
            try:
                resp = await asyncio.wait_for(chain(request), timeout=route.timeout)
            except TimeoutError as exc:
                raise RequestTimeoutError("Request handler timed out.") from exc
        else:
            resp = await chain(request)
        check_unawaited(request)  # an un-awaited authorize() in route middleware fails closed too
        return resp

    async def _run_post_response(
        self, request: Request, unit: UnitScope, reporter: ErrorReporterProtocol | None
    ) -> None:
        after_hooks = request.pop_after_response()
        if after_hooks:
            snap = snapshot_for_finish()
            for fn in after_hooks:
                await asyncio.create_task(run_hook(fn, reporter, "after_response"), context=snap)
        bg_tasks = request.pop_background_tasks()
        if bg_tasks:
            bg_ctx = create_background_context(unit)
            for fn in bg_tasks:
                await asyncio.create_task(run_hook(fn, reporter, "background"), context=bg_ctx)

    async def _emit(
        self,
        scope: dict[str, Any],
        receive: ASGIReceive,
        send: ASGISend,
        resp: Response,
        bounded: BoundedReceive,
        unit: UnitScope,
        reporter: ErrorReporterProtocol | None,
        head_request: bool,
    ) -> int:
        stop_event: asyncio.Event | None = getattr(self._app, "stop_event", None)
        if resp.stream_factory is not None:
            client_gone = False
            try:
                status, client_gone = await send_stream(
                    send,
                    receive,
                    resp,
                    head_request=head_request,
                    disconnect_event=bounded.disconnected,
                    stop_event=stop_event,
                )
            finally:
                if unit.finisher is not None:
                    await unit.finisher.close(reporter)
            return 499 if client_gone else status

        if unit.finisher is not None:
            await unit.finisher.close(reporter)
        if resp.file_path is not None:
            status = await send_file(
                scope, receive, send, resp, disconnect_event=bounded.disconnected
            )
        else:
            status = await send_buffered(send, resp, head_request=head_request)
        return 499 if bounded.disconnected.is_set() else status

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: ASGIReceive,
        send: ASGISend,
    ) -> None:
        scope_type = scope.get("type")
        if scope_type == "lifespan":
            await handle_lifespan(receive, send, self._lifespan_startup, self._lifespan_shutdown)
            return
        if scope_type == "websocket":
            await handle_websocket(self, scope, receive, send)
            return
        if scope_type != "http":
            return

        method = str(scope.get("method", "GET")).upper()
        path = normalize_uri(str(scope.get("path", "/")))
        if (
            self._health_path is not None
            and method in ("GET", "HEAD")
            and path == self._health_path
        ):
            await send_buffered(send, text("ok", status=200), head_request=(method == "HEAD"))
            return
        if self._ready_path is not None and method in ("GET", "HEAD") and path == self._ready_path:
            ready_resp = await build_readiness_response(self._app)
            await send_buffered(send, ready_resp, head_request=(method == "HEAD"))
            return

        started = time.perf_counter()
        in_flight_tracked = record_http_start(self._app)
        metrics_recorded = False
        headers, ip, is_secure, host = resolve_proxy_context(self._proxies, scope)
        request_id = resolve_request_id(headers)

        max_body, max_upload, body_timeout, debug, env, access_level = self._limits_and_env()
        ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        bounded = BoundedReceive(
            receive,
            max_bytes=max_upload if ctype == "multipart/form-data" else max_body,
            body_timeout=body_timeout,
            content_length=parse_content_length(headers),
        )
        req = Request(
            scope, bounded, headers=headers, ip=ip, is_secure=is_secure,
            host=host, app=self._app, path=path, request_id=request_id,
        )  # fmt: skip
        if is_api_path(path, self._api_prefix):
            req.set_route_info(name="", pattern="", path_params={}, json_only=True)
        reporter = resolve_reporter(self._app)
        tracer = resolve_tracer(self._app)
        tracing_cfg = getattr(getattr(self._app, "config", None), "tracing", None)
        ignore_incoming = bool(getattr(tracing_cfg, "ignore_incoming_headers", False))
        incoming_trace = None if ignore_incoming else parse_traceparent(headers.get("traceparent"))
        status = 500
        duration_ms = 0.0

        try:
            async with enter_unit(self._app, request=req, reporter=reporter) as unit:
                if incoming_trace is not None:
                    set_trace_context(incoming_trace)
                set_log_attrs(
                    merge_cow_attrs(
                        get_log_attrs(),
                        {"request_id": request_id, "method": req.method, "path": req.path},
                    )
                )
                async with tracer.start_span(
                    "http.request", {"http.request.method": req.method}
                ) as span:
                    recorded_error = False

                    async def _dispatch_inner(inner_req: Request) -> Response:
                        nonlocal recorded_error
                        try:
                            return await self._dispatch_route(inner_req)
                        except ClientDisconnectedError:
                            raise
                        except PrecognitionShortCircuit as signal:
                            return signal.response
                        except Exception as exc:
                            if not isinstance(exc, HttpError) or exc.status_code >= 500:
                                span.record_exception(exc)
                                recorded_error = True
                            return await handle_error(
                                inner_req, exc, debug=debug, errors_cfg=self._errors
                            )

                    resp: Response | None = None
                    try:
                        bounded.check_content_length()
                        pipeline = compose(self._middleware.global_.items(), _dispatch_inner)
                        resp = await pipeline(req)
                    except ClientDisconnectedError:
                        status = 499
                    except PrecognitionShortCircuit as signal:
                        resp = ensure_security_headers(signal.response)
                    except Exception as exc:
                        if not isinstance(exc, HttpError) or exc.status_code >= 500:
                            span.record_exception(exc)
                            recorded_error = True
                        resp = ensure_security_headers(
                            await handle_error(req, exc, debug=debug, errors_cfg=self._errors)
                        )
                    if resp is not None:
                        resp = apply_reason(resp, req, debug=debug, env=env)
                        # A file, such as a script or a style sheet, is the same for everyone.
                        for header in req.vary if resp.file_path is None else ():
                            resp = resp.with_vary(header)
                        if "x-request-id" not in resp.headers:
                            resp = resp.with_header("X-Request-Id", request_id)
                        status = await self._emit(
                            scope,
                            receive,
                            send,
                            resp,
                            bounded,
                            unit,
                            reporter,
                            req.method == "HEAD",
                        )
                    duration_s = time.perf_counter() - started
                    duration_ms = duration_s * 1000.0
                    span.set_attribute("http.route", req.route_pattern or "unmatched")
                    span.set_attribute("http.response.status_code", status)
                    if status >= 500 and not recorded_error:
                        set_error = getattr(span, "set_error", None)
                        if callable(set_error):
                            set_error(f"HTTP {status}")
                    record_http_finish(
                        self._app,
                        method=req.method,
                        route_pattern=req.route_pattern,
                        status=status,
                        duration_seconds=duration_s,
                        decrement_in_flight=in_flight_tracked,
                    )
                    metrics_recorded = True
                    if resp is not None:
                        await self._run_post_response(req, unit, reporter)
                log_access(
                    self._app, env, req, status, duration_ms, request_id, access_level=access_level
                )
        finally:
            if in_flight_tracked and not metrics_recorded:
                record_http_finish(
                    self._app,
                    method=req.method,
                    route_pattern=req.route_pattern,
                    status=status,
                    duration_seconds=time.perf_counter() - started,
                    decrement_in_flight=True,
                )
            await req.close()
