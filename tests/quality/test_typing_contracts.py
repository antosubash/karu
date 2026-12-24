"""Static and runtime smoke tests for PEP 695 generic contracts under ty."""

from __future__ import annotations

from typing import assert_type

from karu._internal.json import UNSET, Sometimes
from karu._internal.protocols import Clock, NoOpTracer, RouteKeyable, TelemetryTracer
from karu._internal.scope import FrozenClock
from karu.queue import job
from karu.queue.job import FunctionJob


class _SampleModel:
    def __init__(self, key: int) -> None:
        self._key = key

    def route_key(self) -> int:
        return self._key

    def route_key_name(self) -> str:
        return "sample"


def _unwrap_sometimes[T](value: Sometimes[T], default: T) -> T:
    return value.value_or(default)


def _accept_clock(clock: Clock) -> int:
    return clock.now().year


def _accept_route_key(model: RouteKeyable) -> str | int:
    return model.route_key()


def _accept_tracer(tracer: TelemetryTracer) -> TelemetryTracer:
    return tracer


def test_generic_and_protocol_contracts() -> None:
    s_unset: Sometimes[str] = Sometimes(UNSET)
    s_set: Sometimes[str] = Sometimes("hello")
    assert _unwrap_sometimes(s_unset, "fallback") == "fallback"
    assert _unwrap_sometimes(s_set, "fallback") == "hello"

    clock = FrozenClock()
    assert _accept_clock(clock) >= 2026
    assert _accept_route_key(_SampleModel(7)) == 7
    assert isinstance(_accept_tracer(NoOpTracer()), NoOpTracer)


@job
class _PlainJob:
    def __init__(self, id: int) -> None:
        self.id = id


@job(tries=2)
class _OptionsJob(_PlainJob): ...


@job(queue="mail")
async def _function_job(user_id: int) -> None:
    del user_id


def test_job_decorator_keeps_types() -> None:
    assert_type(_PlainJob(1), _PlainJob)
    assert_type(_OptionsJob(1), _OptionsJob)
    made = _function_job(user_id=1)
    assert_type(made, FunctionJob)
    assert made.kwargs == {"user_id": 1} == _function_job(1).kwargs
