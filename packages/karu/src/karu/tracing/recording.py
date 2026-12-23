"""Zero-dependency in-memory RecordingTracer and RecordedSpan for tests and local inspection."""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

from karu.tracing.context import current_trace_context

__all__ = ["RecordedSpan", "RecordingTracer"]


@dataclass(slots=True)
class RecordedSpan:
    """In-memory span captured by RecordingTracer."""

    name: str
    attributes: dict[str, Any] = field(default_factory=dict)
    exceptions: list[BaseException] = field(default_factory=list)
    started_at: float = field(default_factory=time.perf_counter)
    ended_at: float | None = None
    parent_name: str | None = None
    trace_id: str | None = None
    parent_span_id: str | None = None

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def record_exception(self, exc: BaseException) -> None:
        self.exceptions.append(exc)

    @property
    def duration_ms(self) -> float | None:
        if self.ended_at is None:
            return None
        return max(0.0, (self.ended_at - self.started_at) * 1000.0)


class RecordingTracer:
    """Per-instance in-memory TelemetryTracer recording all started spans."""

    def __init__(self) -> None:
        self.spans: list[RecordedSpan] = []
        self._active_span: contextvars.ContextVar[RecordedSpan | None] = contextvars.ContextVar(
            f"karu_recording_span_{id(self)}", default=None
        )

    @contextlib.asynccontextmanager
    async def start_span(
        self,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> AsyncGenerator[RecordedSpan]:
        parent = self._active_span.get()
        incoming = current_trace_context() if parent is None else None
        span = RecordedSpan(
            name=name,
            attributes=dict(attributes) if attributes else {},
            parent_name=parent.name if parent is not None else None,
            trace_id=(
                parent.trace_id
                if parent is not None
                else (incoming.trace_id if incoming is not None else None)
            ),
            parent_span_id=(incoming.span_id if parent is None and incoming is not None else None),
        )
        self.spans.append(span)
        token = self._active_span.set(span)
        try:
            yield span
        finally:
            span.ended_at = time.perf_counter()
            self._active_span.reset(token)

    def find(self, name: str) -> list[RecordedSpan]:
        """Return all recorded spans matching ``name`` in start order."""
        return [span for span in self.spans if span.name == name]

    def clear(self) -> None:
        """Clear all recorded spans."""
        self.spans.clear()
