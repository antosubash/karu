"""Static and runtime smoke tests for PEP 695 generic contracts under ty."""

from __future__ import annotations

from karu._internal.json import UNSET, Sometimes
from karu._internal.protocols import Clock, NoOpTracer, RouteKeyable, TelemetryTracer
from karu._internal.scope import FrozenClock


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
