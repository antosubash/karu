"""Per-App tracing facade, RecordingTracer, and OpenTelemetry adapter for Karu."""

from karu._internal.protocols import TelemetrySpan, TelemetryTracer
from karu.tracing.context import (
    TraceContext,
    active_traceparent,
    active_tracer,
    current_trace_context,
    parse_traceparent,
    start,
)
from karu.tracing.otel import OTelConfig, OTelTracer
from karu.tracing.recording import RecordedSpan, RecordingTracer

__all__ = [
    "OTelConfig",
    "OTelTracer",
    "RecordedSpan",
    "RecordingTracer",
    "TelemetrySpan",
    "TelemetryTracer",
    "TraceContext",
    "active_traceparent",
    "active_tracer",
    "current_trace_context",
    "parse_traceparent",
    "start",
]
