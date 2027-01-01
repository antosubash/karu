"""Hardened dynamic micro-batcher with eviction, shielding, isolation, and OTel span links."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import sys
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Self

from karu import tracing

from karu_ml.errors import InferenceOutputMismatchError, ModelOverloadedError
from karu_ml.pool import InferencePool

__all__ = ["MicroBatcher"]

type BatchFn[In, Out] = Callable[[Sequence[In]], Sequence[Out] | Awaitable[Sequence[Out]]]


@dataclass(slots=True)
class _BatchItem[In, Out]:
    payload: In
    future: asyncio.Future[Out]
    deadline: float | None
    traceparent: str | None
    otel_span_context: Any
    on_complete: Callable[[], None] | None = None
    cancelled: bool = False
    dispatched: bool = False
    slot_released: bool = False
    completed: bool = False

    def finish_once(self) -> None:
        if not self.completed:
            self.completed = True
            if self.on_complete is not None:
                self.on_complete()


def _capture_otel_span_context() -> Any:
    """Capture the current OTel SpanContext for span linking if OTel is already loaded."""
    otel_trace = sys.modules.get("opentelemetry.trace")
    if otel_trace is None:
        return None
    get_current = getattr(otel_trace, "get_current_span", None)
    if not callable(get_current):
        return None
    span = get_current()
    get_ctx = getattr(span, "get_span_context", None)
    if not callable(get_ctx):
        return None
    ctx = get_ctx()
    return ctx if ctx is not None and getattr(ctx, "is_valid", False) else None


@contextlib.contextmanager
def _otel_linked_span(name: str, contexts: Sequence[Any], attrs: dict[str, Any]) -> Any:
    """Start an OTel span with Span Links to caller contexts when OTel is loaded."""
    otel_trace = sys.modules.get("opentelemetry.trace")
    if otel_trace is None or not contexts:
        yield
        return
    link_cls = getattr(otel_trace, "Link", None)
    get_tracer = getattr(otel_trace, "get_tracer", None)
    if not callable(link_cls) or not callable(get_tracer):
        yield
        return
    links = [link_cls(ctx) for ctx in contexts]
    tracer = get_tracer("karu_ml")
    with tracer.start_as_current_span(name, links=links, attributes=attrs):
        yield


class MicroBatcher[In, Out]:
    """Coalesce concurrent single-item predictions into bounded batches.

    Guarantees:
    - Unified admission backpressure (``max_queued`` -> HTTP 503 :class:`ModelOverloadedError`).
    - Pre-dispatch eviction of cancelled or deadline-expired callers.
    - Post-dispatch shielding so one caller's cancel never aborts the shared batch.
    - Output length verification raising :class:`InferenceOutputMismatchError`.
    - Per-item ``Exception`` isolation when ``batch_fn`` returns an ``Exception`` element.
    - Clean app-level execution context (never leaks a caller's request ``UnitScope``).
    """

    def __init__(
        self,
        batch_fn: BatchFn[In, Out],
        *,
        max_batch_size: int = 32,
        max_wait_ms: float = 5.0,
        max_queued: int = 256,
        pool: InferencePool | None = None,
        model_name: str = "",
        timeout: float | None = None,
        app: Any = None,
    ) -> None:
        if max_batch_size < 1:
            raise ValueError(f"max_batch_size must be >= 1, got {max_batch_size}.")
        if max_wait_ms < 0:
            raise ValueError(f"max_wait_ms must be >= 0, got {max_wait_ms}.")
        if max_queued < 1:
            raise ValueError(f"max_queued must be >= 1, got {max_queued}.")
        if timeout is not None and timeout <= 0:
            raise ValueError(f"timeout must be > 0, got {timeout}.")

        self._batch_fn = batch_fn
        self._max_batch_size = max_batch_size
        self._max_wait_s = max_wait_ms / 1000.0
        self._max_queued = max_queued
        self._pool = pool
        self._model_name = model_name
        self._default_timeout = timeout
        self._app = app
        self._is_coro = inspect.iscoroutinefunction(batch_fn)

        self._queue: deque[_BatchItem[In, Out]] = deque()
        self._in_flight = 0
        self._closed = False
        self._wakeup: asyncio.Event | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._dispatch_tasks: set[asyncio.Task[None]] = set()

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def is_closed(self) -> bool:
        return self._closed

    def _release_slot(self, item: _BatchItem[In, Out]) -> None:
        if not item.slot_released:
            item.slot_released = True
            self._in_flight -= 1
            item.finish_once()

    def _ensure_started(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._wakeup is None:
            self._wakeup = asyncio.Event()
        if self._loop_task is None or self._loop_task.done():
            # Blank Context ensures the dispatch loop never inherits any caller's UnitScope.
            self._loop_task = loop.create_task(
                self._run_loop(),
                context=contextvars.Context(),
            )

    async def submit(
        self,
        payload: In,
        *,
        timeout: float | None = None,
        on_complete: Callable[[], None] | None = None,
    ) -> Out:
        """Enqueue one item for batched inference and await its individual result."""
        if self._closed:
            if on_complete is not None:
                on_complete()
            raise ModelOverloadedError("MicroBatcher is shut down.")
        if self._in_flight >= self._max_queued:
            if on_complete is not None:
                on_complete()
            raise ModelOverloadedError(
                f"MicroBatcher overloaded ({self._in_flight}/{self._max_queued} queued)."
            )

        effective_timeout = self._default_timeout if timeout is None else timeout
        if effective_timeout is not None and effective_timeout <= 0:
            if on_complete is not None:
                on_complete()
            raise ValueError(f"timeout must be > 0, got {effective_timeout}.")

        loop = asyncio.get_running_loop()
        self._ensure_started(loop)

        deadline = None if effective_timeout is None else loop.time() + effective_timeout
        fut: asyncio.Future[Out] = loop.create_future()
        item = _BatchItem(
            payload=payload,
            future=fut,
            deadline=deadline,
            traceparent=tracing.active_traceparent(),
            otel_span_context=_capture_otel_span_context(),
            on_complete=on_complete,
        )
        self._in_flight += 1
        self._queue.append(item)
        if self._wakeup is not None:
            self._wakeup.set()

        try:
            async with asyncio.timeout(effective_timeout):
                return await asyncio.shield(fut)
        except BaseException:
            item.cancelled = True
            if not fut.done():
                fut.cancel()
            if not item.dispatched:
                self._release_slot(item)
            raise

    async def _run_loop(self) -> None:
        loop = asyncio.get_running_loop()
        wakeup = self._wakeup
        if wakeup is None:
            return

        while True:
            if not self._queue:
                if self._closed:
                    return
                wakeup.clear()
                await wakeup.wait()
                continue

            if (
                len(self._queue) < self._max_batch_size
                and self._max_wait_s > 0
                and not self._closed
            ):
                deadline = loop.time() + self._max_wait_s
                while len(self._queue) < self._max_batch_size and not self._closed:
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    wakeup.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(wakeup.wait(), timeout=remaining)

            batch = self._pop_live_batch(loop.time())
            if not batch:
                continue

            task = loop.create_task(
                self._dispatch_batch(batch),
                context=contextvars.Context(),
            )
            self._dispatch_tasks.add(task)
            task.add_done_callback(self._dispatch_tasks.discard)

    def _pop_live_batch(self, now: float) -> list[_BatchItem[In, Out]]:
        """Pop up to ``max_batch_size`` live items, evicting cancelled and expired ones."""
        live: list[_BatchItem[In, Out]] = []
        while self._queue and len(live) < self._max_batch_size:
            item = self._queue.popleft()
            if item.cancelled or item.future.done():
                self._release_slot(item)
                continue
            if item.deadline is not None and now >= item.deadline:
                self._release_slot(item)
                if not item.future.done():
                    item.future.set_exception(TimeoutError("Batch item expired before dispatch."))
                continue
            item.dispatched = True
            live.append(item)
        return live

    async def _dispatch_batch(self, batch: list[_BatchItem[In, Out]]) -> None:
        payloads = [item.payload for item in batch]
        otel_contexts = [
            item.otel_span_context for item in batch if item.otel_span_context is not None
        ]
        span_name = f"ml.batch:{self._model_name}" if self._model_name else "ml.batch"
        attrs: dict[str, Any] = {
            "ml.batch.size": len(batch),
            "ml.model": self._model_name,
        }
        traceparents = [item.traceparent for item in batch if item.traceparent]
        if traceparents:
            attrs["ml.batch.linked_traces"] = len(traceparents)

        def _release_batch() -> None:
            for item in batch:
                self._release_slot(item)

        handed_off = False
        try:
            async with self._app_context():
                with _otel_linked_span(span_name, otel_contexts, attrs):
                    async with tracing.start(span_name, **attrs):
                        if not self._is_coro and self._pool is not None:
                            handed_off = True
                            outputs = await self._invoke_batch(payloads, on_complete=_release_batch)
                        else:
                            outputs = await self._invoke_batch(payloads)
            output_list = list(outputs)
            if len(output_list) != len(batch):
                raise InferenceOutputMismatchError(
                    f"Expected {len(batch)} outputs from batch inference, got {len(output_list)}."
                )
        except Exception as exc:
            for item in batch:
                if not item.future.done():
                    item.future.set_exception(exc)
            return
        finally:
            if not handed_off:
                _release_batch()

        for item, output in zip(batch, output_list, strict=True):
            if item.future.done():
                continue
            if isinstance(output, Exception):
                item.future.set_exception(output)
            else:
                item.future.set_result(output)

    @contextlib.asynccontextmanager
    async def _app_context(self) -> Any:
        scope_fn = getattr(self._app, "scope", None)
        if callable(scope_fn):
            async with scope_fn(with_finish=False):
                yield
        else:
            yield

    async def _invoke_batch(
        self,
        payloads: Sequence[In],
        *,
        on_complete: Callable[[], None] | None = None,
    ) -> Sequence[Out]:
        if self._is_coro:
            result = self._batch_fn(payloads)
            if inspect.isawaitable(result):
                return await result
            return result
        if self._pool is not None:
            raw = await self._pool.submit(
                self._batch_fn,
                payloads,
                span_name=f"ml.batch.exec:{self._model_name}"
                if self._model_name
                else "ml.batch.exec",
                span_attrs={"ml.batch.size": len(payloads), "ml.model": self._model_name},
                on_complete=on_complete,
            )
            if inspect.isawaitable(raw):
                return await raw
            return raw
        raw_local = await asyncio.to_thread(self._batch_fn, payloads)
        if inspect.isawaitable(raw_local):
            return await raw_local
        return raw_local

    async def shutdown(self, *, timeout: float = 5.0) -> None:
        """Stop accepting new items, drain in-flight batches up to ``timeout``, fail leftovers."""
        self._closed = True
        if self._wakeup is not None:
            self._wakeup.set()

        while self._queue:
            item = self._queue.popleft()
            self._release_slot(item)
            if not item.future.done():
                item.future.set_exception(ModelOverloadedError("MicroBatcher is shut down."))

        if self._loop_task is not None and not self._loop_task.done():
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(self._loop_task, timeout=min(timeout, 1.0))
            if not self._loop_task.done():
                self._loop_task.cancel()

        pending = tuple(self._dispatch_tasks)
        if pending and timeout > 0:
            await asyncio.wait(pending, timeout=timeout)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.shutdown()
