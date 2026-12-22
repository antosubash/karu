"""Per-App tracing facade, RecordingTracer, and OpenTelemetry adapter for Karu."""

from karu.tracing.context import active_tracer, start
from karu.tracing.otel import OTelConfig, OTelTracer
from karu.tracing.recording import RecordedSpan, RecordingTracer

__all__ = [
    "OTelConfig",
    "OTelTracer",
    "RecordedSpan",
    "RecordingTracer",
    "active_tracer",
    "start",
]
