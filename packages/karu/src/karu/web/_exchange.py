"""One HTTP request/response exchange: errors become responses, then the result is sent."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any, NamedTuple

from karu._internal.errors import (
    BadRequestError,
    ClientDisconnectedError,
    ServiceUnavailableError,
)
from karu._internal.lifecycle import leave_held_test_tx
from karu._internal.protocols import ErrorReporterProtocol
from karu._internal.response_hooks import apply_response_hooks
from karu._internal.scope import (
    UnitScope,
    create_background_context,
    current_unit,
    snapshot_for_finish,
)
from karu._internal.security_log import log_warning
from karu.middleware.base import Middleware, Next
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web.asgi import (
    ensure_security_headers,
    has_nul,
    keep_cookies_private,
    keep_private_page_unstored,
    run_hook,
)
from karu.web.body import ASGIReceive, BoundedReceive
from karu.web.errors import (
    Errors,
    handle_error,
    is_server_error,
    render_error,
    report_error,
)
from karu.web.reasons import apply_reason
from karu.web.request import Request
from karu.web.response import Response
from karu.web.send import ASGISend, send_buffered, send_file, send_stream

__all__ = ["HttpExchange", "KernelSettings", "compile_global_pipeline"]


class KernelSettings(NamedTuple):
    """Request limits and environment read from the App's config."""

    max_body: int = 10 * 1024 * 1024
    max_upload: int = 50 * 1024 * 1024
    body_timeout: float = 60.0
    debug: bool = False
    env: str = "production"
    access_level: str = ""
    ignore_incoming_headers: bool = False


def _resolve_exchange(request: Request) -> HttpExchange:
    exchange: HttpExchange | None = getattr(request, "_exchange", None)
    if exchange is not None:
        return exchange
    unit = current_unit()
    if unit is not None and unit.request is not None:
        exchange = getattr(unit.request, "_exchange", None)
        if exchange is not None:
            return exchange
    raise RuntimeError("No active HttpExchange for request.")


def _wrap_middleware(next_fn: Next, middleware: Middleware) -> Next:
    async def _step(request: Request) -> Response:
        try:
            return await middleware.handle(request, next_fn)
        except ClientDisconnectedError:
            raise
        except Exception as exc:
            return await _resolve_exchange(request)._to_outer_response(request, exc)

    return _step


def compile_global_pipeline(dispatch: Next, middleware: Sequence[Middleware]) -> Next:
    """Compile the global middleware error-catching chain once for reuse across requests."""

    async def _inner(request: Request) -> Response:
        try:
            return await dispatch(request)
        except ClientDisconnectedError:
            raise
        except Exception as exc:
            return await _resolve_exchange(request)._to_response(request, exc)

    pipeline: Next = _inner
    for mw in reversed(middleware):
        pipeline = _wrap_middleware(pipeline, mw)
    return pipeline


async def _refuse_nul(request: Request) -> Response:
    error = BadRequestError("The address holds a NUL character.")
    return await _resolve_exchange(request)._to_outer_response(request, error)


def _cut_off_by_shutdown(exc: asyncio.CancelledError) -> bool:
    """Whether Uvicorn cancelled the request because ``--timeout-graceful-shutdown`` passed."""
    return any("timeout graceful shutdown" in str(arg) for arg in exc.args)


class HttpExchange:
    """Run the global middleware for one request and send what it returns."""

    __slots__ = (
        "_answered",
        "_bounded",
        "_errors",
        "_needs_security_headers",
        "_raw_send",
        "_receive",
        "_reporter",
        "_request",
        "_response_started",
        "_settings",
        "_span",
        "_stop_event",
        "_unit",
        "broken_off",
        "error_recorded",
    )

    def __init__(
        self,
        request: Request,
        receive: ASGIReceive,
        send: ASGISend,
        bounded: BoundedReceive,
        *,
        settings: KernelSettings,
        errors: Errors | None,
        unit: UnitScope,
        span: Any,
        reporter: ErrorReporterProtocol | None,
        stop_event: asyncio.Event | None,
    ) -> None:
        self._request = request
        self._receive = receive
        self._raw_send = send
        self._bounded = bounded
        self._settings = settings
        self._errors = errors
        self._unit = unit
        self._span = span
        self._reporter = reporter
        self._stop_event = stop_event
        self._response_started = False
        self._needs_security_headers = False
        self._answered = False
        self.error_recorded = False
        self.broken_off: Exception | None = None
        """The error that ended a response after its status line had been sent."""

    async def run(
        self,
        dispatch: Next,
        middleware: Sequence[Middleware],
        *,
        pipeline: Next | None = None,
    ) -> int:
        """Answer the request and return the status to log (499 when the client went away)."""
        compiled = (
            pipeline if pipeline is not None else compile_global_pipeline(dispatch, middleware)
        )
        self._request._exchange = self
        if has_nul(self._request.path, self._request.raw_query):
            # No global middleware or handler may see it: a query of theirs would fail.
            compiled = _refuse_nul
        try:
            resp = await compiled(self._request)
            self._answered = True
            return await self._send_or_error(resp)
        except ClientDisconnectedError:
            return 499
        except asyncio.CancelledError as exc:
            if self._response_started or not _cut_off_by_shutdown(exc):
                raise
            return await self._say_shutting_down()
        except Exception as exc:
            self.broken_off = exc
            self._record(exc)
            await report_error(self._request, exc, self._errors)
            return 500
        finally:
            self._request._exchange = None

    async def _say_shutting_down(self) -> int:
        """Answer 503 to a request that the server stopped waiting for.

        Uvicorn would otherwise send a plain 500 and log the whole cancellation.
        """
        if (task := asyncio.current_task()) is not None:
            task.uncancel()
        request = self._request
        log_warning(
            request.app.logger,
            "http.request.cut_off",
            detail="The server shut down before the request finished.",
        )
        self._needs_security_headers = True
        # Not handle_error: a deployment that cut a slow request short is not the app's error.
        stopping = ServiceUnavailableError("The server is shutting down.")
        return await self._finalize_and_send(render_error(request, stopping))

    async def run_hooks(self) -> None:
        """Run ``after_response`` and ``background`` hooks, unless the client left before that."""
        if not self._answered:
            return
        after_hooks = self._request.pop_after_response()
        if after_hooks:
            snap = snapshot_for_finish()
            leave_held_test_tx(snap)
            for fn in after_hooks:
                await asyncio.create_task(
                    run_hook(fn, self._reporter, "after_response"), context=snap
                )
        bg_tasks = self._request.pop_background_tasks()
        if bg_tasks:
            bg_ctx = create_background_context(self._unit)
            for fn in bg_tasks:
                await asyncio.create_task(
                    run_hook(fn, self._reporter, "background"), context=bg_ctx
                )

    def _record(self, exc: Exception) -> None:
        if is_server_error(exc):
            self._span.record_exception(exc)
            self.error_recorded = True

    async def _to_response(self, request: Request, exc: Exception) -> Response:
        if isinstance(exc, PrecognitionShortCircuit):
            return exc.response
        self._record(exc)
        return await handle_error(request, exc, debug=self._settings.debug, errors_cfg=self._errors)

    async def _to_outer_response(self, request: Request, exc: Exception) -> Response:
        """Like ``_to_response``, for errors that ``SecurityHeaders`` may not have seen."""
        self._needs_security_headers = True
        return await self._to_response(request, exc)

    async def _send_or_error(self, resp: Response) -> int:
        try:
            return await self._finalize_and_send(resp)
        except Exception as exc:
            if self._response_started or isinstance(exc, ClientDisconnectedError):
                raise
            # Nothing is sent yet, e.g. a missing file, so the client can still get an error.
            return await self._finalize_and_send(await self._to_outer_response(self._request, exc))

    async def _finalize_and_send(self, resp: Response) -> int:
        request, settings = self._request, self._settings
        if self._needs_security_headers:
            resp = ensure_security_headers(resp)
        resp = apply_reason(resp, request, debug=settings.debug, env=settings.env)
        if request.vary:
            resp = resp.with_vary(", ".join(request.vary))
        resp = keep_private_page_unstored(request, apply_response_hooks(self._unit, resp))
        resp = keep_cookies_private(resp)
        if resp.stream_factory is not None:
            if "x-request-id" not in resp.headers:
                resp = resp.with_header("X-Request-Id", request.request_id)
            try:
                status = await send_stream(
                    self._send,
                    self._bounded,
                    resp,
                    head_request=request.method == "HEAD",
                    stop_event=self._stop_event,
                )
            finally:
                finisher = self._unit.finisher
                if finisher is not None and not finisher.close_if_empty():
                    await finisher.close(self._reporter)
        else:
            finisher = self._unit.finisher
            if finisher is not None and not finisher.close_if_empty():
                await finisher.close(self._reporter)
            if resp.file_path is not None:
                if "x-request-id" not in resp.headers:
                    resp = resp.with_header("X-Request-Id", request.request_id)
                status = await send_file(
                    dict(request.scope),
                    self._receive,
                    self._send,
                    resp,
                    disconnect_event=self._bounded.disconnected,
                )
            else:
                status = await send_buffered(
                    self._send,
                    resp,
                    head_request=request.method == "HEAD",
                    request_id=request.request_id,
                )
        return 499 if self._bounded.disconnected.is_set() else status

    async def _send(self, message: dict[str, Any]) -> None:
        try:
            await self._raw_send(message)
        except OSError as exc:  # how ASGI 2.4 servers say that the client is gone
            self._bounded.disconnected.set()
            raise ClientDisconnectedError("Client disconnected.") from exc
        self._response_started = True
