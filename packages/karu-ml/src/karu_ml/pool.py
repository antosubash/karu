"""Bounded thread-based inference pool with admission control and non-blocking shutdown."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Self

from karu import tracing

from karu_ml.errors import ModelOverloadedError

__all__ = ["InferencePool"]


def _consume_future_exception(fut: asyncio.Future[Any]) -> None:
    """Prevent 'Future exception was never retrieved' when a caller timed out early."""
    if not fut.cancelled():
        fut.exception()


class InferencePool:
    """Bounded ``ThreadPoolExecutor`` pool with unified admission backpressure.

    Total admitted calls are capped at ``max_workers + max_queued``; excess calls fail
    immediately with :class:`ModelOverloadedError` (HTTP 503).
    """

    def __init__(
        self,
        *,
        max_workers: int = 2,
        max_queued: int = 64,
        default_timeout: float | None = None,
        shutdown_timeout: float = 5.0,
        thread_name_prefix: str = "karu-ml",
    ) -> None:
        if max_workers < 1:
            raise ValueError(f"max_workers must be >= 1, got {max_workers}.")
        if max_queued < 0:
            raise ValueError(f"max_queued must be >= 0, got {max_queued}.")
        if default_timeout is not None and default_timeout <= 0:
            raise ValueError(f"default_timeout must be > 0, got {default_timeout}.")
        if shutdown_timeout < 0:
            raise ValueError(f"shutdown_timeout must be >= 0, got {shutdown_timeout}.")

        self._max_workers = max_workers
        self._max_queued = max_queued
        self._max_admitted = max_workers + max_queued
        self._default_timeout = default_timeout
        self._shutdown_timeout = shutdown_timeout
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._worker_sem = asyncio.Semaphore(max_workers)
        self._in_flight = 0
        self._closed = False
        self._active_futures: set[asyncio.Future[Any]] = set()

    @property
    def max_workers(self) -> int:
        return self._max_workers

    @property
    def max_queued(self) -> int:
        return self._max_queued

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def submit[R](
        self,
        fn: Callable[..., R],
        *args: Any,
        timeout: float | None = None,
        span_name: str = "ml.inference",
        span_attrs: Mapping[str, Any] | None = None,
        on_complete: Callable[[], None] | None = None,
    ) -> R:
        """Run ``fn(*args)`` on a bounded worker thread with admission control and timeout."""
        if self._closed:
            if on_complete is not None:
                on_complete()
            raise ModelOverloadedError("InferencePool is shut down.")
        if self._in_flight >= self._max_admitted:
            if on_complete is not None:
                on_complete()
            raise ModelOverloadedError(
                f"InferencePool overloaded ({self._in_flight}/{self._max_admitted} admitted)."
            )

        effective_timeout = self._default_timeout if timeout is None else timeout
        if effective_timeout is not None and effective_timeout <= 0:
            if on_complete is not None:
                on_complete()
            raise ValueError(f"timeout must be > 0, got {effective_timeout}.")

        self._in_flight += 1
        acquired_worker = False
        handed_off = False
        attrs = dict(span_attrs) if span_attrs else {}

        try:
            async with tracing.start(span_name, **attrs):
                async with asyncio.timeout(effective_timeout):
                    await self._worker_sem.acquire()
                    acquired_worker = True

                    if self._closed:
                        raise ModelOverloadedError("InferencePool is shut down.")

                    loop = asyncio.get_running_loop()
                    call: Callable[[], R] = functools.partial(fn, *args) if args else fn
                    fut: asyncio.Future[R] = loop.run_in_executor(self._executor, call)
                    self._active_futures.add(fut)
                    handed_off = True

                    def _on_done(done_fut: asyncio.Future[R]) -> None:
                        self._active_futures.discard(done_fut)
                        self._worker_sem.release()
                        self._in_flight -= 1
                        _consume_future_exception(done_fut)
                        if on_complete is not None:
                            on_complete()

                    fut.add_done_callback(_on_done)
                    return await asyncio.shield(fut)
        finally:
            if not handed_off:
                if acquired_worker:
                    self._worker_sem.release()
                self._in_flight -= 1
                if on_complete is not None:
                    on_complete()

    async def shutdown(self, *, timeout: float | None = None) -> None:
        """Stop accepting new work, wait up to ``timeout`` without blocking the loop, then close."""
        self._closed = True
        wait_timeout = self._shutdown_timeout if timeout is None else timeout
        pending = tuple(self._active_futures)
        if pending and wait_timeout > 0:
            await asyncio.wait(pending, timeout=wait_timeout)
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.shutdown()
