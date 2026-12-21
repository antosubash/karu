"""Round 5 DX regressions: queue job options, middleware, listeners, and worker logs."""

from __future__ import annotations

from typing import Any

import pytest

from karu import Options
from karu.queue import JobEnvelope, job, job_options_of
from karu.testing import TestClient

_seen: list[str] = []


class _Recorder:
    def __init__(self, label: str = "rec") -> None:
        self.label = label

    async def handle(self, job_obj: Any, envelope: JobEnvelope, next: Any) -> Any:
        _seen.append(self.label)
        return await next()


@job
class _MethodMiddlewareJob:
    def middleware(self) -> list[Any]:
        return [_Recorder("method")]

    async def handle(self) -> None:
        _seen.append("handled")


@job(middleware=(_Recorder("decorator"),))
class _MergedMiddlewareJob:
    def middleware(self) -> list[Any]:
        return [_Recorder("method")]

    async def handle(self) -> None:
        _seen.append("handled")


async def test_job_middleware_method_is_honoured() -> None:
    _seen.clear()
    async with TestClient(Options(jobs=[_MethodMiddlewareJob])) as c:
        await c.app.queue.dispatch(_MethodMiddlewareJob())
    assert _seen == ["method", "handled"]


async def test_job_middleware_method_merges_with_decorator_middleware() -> None:
    _seen.clear()
    async with TestClient(Options(jobs=[_MergedMiddlewareJob])) as c:
        await c.app.queue.dispatch(_MergedMiddlewareJob())
    assert _seen == ["decorator", "method", "handled"]
    assert len(job_options_of(_MergedMiddlewareJob())["middleware"]) == 2


def test_job_middleware_invalid_type_fails_at_decoration() -> None:
    with pytest.raises(TypeError, match="middleware"):

        @job
        class _Bad:
            middleware = "nope"

            async def handle(self) -> None:
                return None


class _QueueBase:
    queue = "default"
    tries = 1
    timeout = 10.0
    backoff = (2.0,)


@job(queue="polls", tries=3, timeout=60.0, backoff=(1.0, 5.0, 30.0))
class _SubclassedJob(_QueueBase):
    async def handle(self) -> None:
        return None


@job
class _PlainSubclass(_QueueBase):
    async def handle(self) -> None:
        return None


def test_explicit_decorator_arguments_always_win() -> None:
    # Even when the explicit value equals the decorator's default.
    assert _SubclassedJob.queue == "polls"
    assert _SubclassedJob.tries == 3
    assert _SubclassedJob.timeout == 60.0
    assert _SubclassedJob.backoff == (1.0, 5.0, 30.0)


def test_class_attributes_win_when_decorator_argument_omitted() -> None:
    assert _PlainSubclass.queue == "default"
    assert _PlainSubclass.tries == 1
    assert _PlainSubclass.timeout == 10.0
    assert _PlainSubclass.backoff == (2.0,)
