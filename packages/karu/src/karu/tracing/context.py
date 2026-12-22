"""Scope-aware tracing helpers and safe span attribute extractors."""

from __future__ import annotations

import re
from contextlib import AbstractAsyncContextManager
from typing import Any
from urllib.parse import urlsplit

from karu._internal.protocols import NoOpTracer, TelemetrySpan, TelemetryTracer
from karu._internal.scope import current_app

__all__ = [
    "active_tracer",
    "extract_sql_operation",
    "extract_url_span_attrs",
    "resolve_app_tracer",
    "start",
]

_NOOP_TRACER = NoOpTracer()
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


def resolve_app_tracer(app: Any) -> TelemetryTracer:
    """Return ``app.tracer`` when it implements TelemetryTracer, else a NoOpTracer."""
    if app is None:
        return _NOOP_TRACER
    tracer = getattr(app, "tracer", None)
    return tracer if isinstance(tracer, TelemetryTracer) else _NOOP_TRACER


def active_tracer() -> TelemetryTracer:
    """Return the active UnitScope App's tracer, or a zero-overhead NoOpTracer."""
    app = current_app()
    if app is None:
        return _NOOP_TRACER
    return resolve_app_tracer(app)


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
