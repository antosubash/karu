"""Scope-aware tracing helpers and safe span attribute extractors."""

from __future__ import annotations

import contextlib
import re
import sys
from collections.abc import Generator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from karu._internal.protocols import NoOpTracer, TelemetrySpan, TelemetryTracer
from karu._internal.scope import current_app, current_unit

__all__ = [
    "TraceContext",
    "active_traceparent",
    "active_tracer",
    "continue_trace",
    "current_trace_context",
    "extract_sql_operation",
    "extract_url_span_attrs",
    "parse_traceparent",
    "resolve_app_tracer",
    "set_trace_context",
    "start",
]

_NOOP_TRACER = NoOpTracer()
_TRACE_CONTEXT_KEY = "_karu_trace_context"
_TRACEPARENT_RE = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_ZERO_TRACE_ID = "0" * 32
_ZERO_SPAN_ID = "0" * 16
_SQL_LEADING_COMMENT_RE = re.compile(
    r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)+",
    re.DOTALL,
)
_SQL_VERB_RE = re.compile(r"^([A-Za-z]+)")
_KNOWN_SQL_VERBS = frozenset(
    {
        "ALTER",
        "ANALYZE",
        "ATTACH",
        "BEGIN",
        "CALL",
        "COMMIT",
        "COPY",
        "CREATE",
        "DELETE",
        "DETACH",
        "DROP",
        "EXPLAIN",
        "GRANT",
        "INSERT",
        "MERGE",
        "PRAGMA",
        "PREPARE",
        "RELEASE",
        "REPLACE",
        "REVOKE",
        "ROLLBACK",
        "SAVEPOINT",
        "SELECT",
        "SET",
        "SHOW",
        "TRUNCATE",
        "UPDATE",
        "VACUUM",
        "VALUES",
        "WITH",
    }
)


@dataclass(frozen=True, slots=True)
class TraceContext:
    """Lightweight W3C Trace Context extracted from a ``traceparent`` header."""

    trace_id: str
    span_id: str
    trace_flags: str = "01"
    version: str = "00"

    def to_traceparent(self) -> str:
        """Format as a W3C ``traceparent`` header value."""
        return f"{self.version}-{self.trace_id}-{self.span_id}-{self.trace_flags}"


def parse_traceparent(header: str | None) -> TraceContext | None:
    """Parse and validate a W3C ``traceparent`` header, returning None if invalid."""
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if match is None:
        return None
    version, trace_id, span_id, trace_flags = match.groups()
    if version == "ff" or trace_id == _ZERO_TRACE_ID or span_id == _ZERO_SPAN_ID:
        return None
    return TraceContext(
        trace_id=trace_id,
        span_id=span_id,
        trace_flags=trace_flags,
        version=version,
    )


def current_trace_context() -> TraceContext | None:
    """Return the incoming/active ``TraceContext`` stored on the current UnitScope, if any."""
    unit = current_unit()
    if unit is None:
        return None
    ctx = unit.get_extra(_TRACE_CONTEXT_KEY)
    return ctx if isinstance(ctx, TraceContext) else None


def set_trace_context(ctx: TraceContext | None) -> None:
    """Store (or clear) the active ``TraceContext`` on the current UnitScope."""
    unit = current_unit()
    if unit is not None:
        unit.set_extra(_TRACE_CONTEXT_KEY, ctx)


@contextlib.contextmanager
def continue_trace(traceparent: str | None, *, leave_span: bool) -> Generator[None]:
    """Make a stored ``traceparent`` the parent of the spans that start in the block.

    With ``leave_span``, it also replaces a span that is active around the block, such as that of
    the code that runs a queue worker. A missing or damaged ``traceparent`` changes nothing.
    """
    ctx = parse_traceparent(traceparent)
    if ctx is None:
        yield
        return
    set_trace_context(ctx)
    otel: Any = sys.modules.get("opentelemetry.context") if leave_span else None
    if otel is None:
        yield
        return
    token = otel.attach(otel.Context())
    try:
        yield
    finally:
        otel.detach(token)


def active_traceparent() -> str | None:
    """Return a W3C ``traceparent`` for the active OTel span or UnitScope trace context."""
    otel_trace = sys.modules.get("opentelemetry.trace")
    if otel_trace is not None:
        get_current = getattr(otel_trace, "get_current_span", None)
        if callable(get_current):
            raw_span = get_current()
            get_ctx = getattr(raw_span, "get_span_context", None)
            if callable(get_ctx):
                span_ctx: Any = get_ctx()
                if span_ctx is not None and getattr(span_ctx, "is_valid", False):
                    trace_id = int(span_ctx.trace_id)
                    span_id = int(span_ctx.span_id)
                    flags = int(getattr(span_ctx, "trace_flags", 0))
                    return f"00-{trace_id:032x}-{span_id:016x}-{flags:02x}"
    ctx = current_trace_context()
    return ctx.to_traceparent() if ctx is not None else None


def resolve_app_tracer(app: Any) -> TelemetryTracer:
    """Return ``app.tracer`` when it implements TelemetryTracer, else a NoOpTracer."""
    if app is None:
        return _NOOP_TRACER
    tracer = getattr(app, "tracer", None)
    return tracer if isinstance(tracer, TelemetryTracer) else _NOOP_TRACER


def active_tracer() -> TelemetryTracer:
    """Return the active UnitScope App's tracer, or a zero-overhead NoOpTracer."""
    return resolve_app_tracer(current_app())


def start(name: str, **attrs: Any) -> AbstractAsyncContextManager[TelemetrySpan]:
    """Start a span on the active UnitScope App's tracer (or NoOpTracer outside a scope)."""
    tracer = active_tracer()
    return tracer.start_span(name, attrs or None)


def extract_sql_operation(sql: str) -> str:
    """Safely extract the leading SQL operation verb without exposing query text or values."""
    if not sql:
        return "QUERY"
    stripped = _SQL_LEADING_COMMENT_RE.sub("", sql)
    match = _SQL_VERB_RE.match(stripped)
    if match is None:
        return "QUERY"
    verb = match.group(1).upper()
    return verb if verb in _KNOWN_SQL_VERBS else "QUERY"


def extract_url_span_attrs(method: str, url: str) -> dict[str, Any]:
    """Extract safe OTel HTTP client span attributes (never leaking userinfo/credentials)."""
    parts = urlsplit(url)
    attrs: dict[str, Any] = {"http.request.method": method.upper()}
    if parts.scheme:
        attrs["url.scheme"] = parts.scheme.lower()
    if parts.hostname:
        attrs["server.address"] = parts.hostname
    return attrs
