"""Per-App OpenTelemetry TracerProvider adapter (never touches global tracer provider)."""

from __future__ import annotations

import contextlib
import copy
import importlib
import math
import traceback
from collections.abc import AsyncGenerator, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Self

from karu._internal.protocols import TelemetrySpan
from karu.log.scrubber import is_refused_secret, object_fields, scrub_value
from karu.tracing.context import TraceContext, current_trace_context

__all__ = ["OTelConfig", "OTelTracer"]

_MISSING_OTEL_MSG = (
    "OpenTelemetry tracing requires the 'karu[otel]' extra. "
    "Install it with: uv add 'karu[otel]' (or pip install 'karu[otel]')."
)


@dataclass(frozen=True, slots=True)
class OTelConfig:
    """Configuration for a per-App OpenTelemetry TracerProvider."""

    service_name: str = "karu"
    otlp_endpoint: str | None = None
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    sample_ratio: float = 1.0
    instrumentation_name: str = "karu"
    instrumentation_version: str = ""

    def validate(self) -> None:
        if not self.service_name or not self.service_name.strip():
            raise ValueError("OTelConfig.service_name must be a non-empty string.")
        ratio = float(self.sample_ratio)
        if not math.isfinite(ratio) or ratio < 0.0 or ratio > 1.0:
            raise ValueError("OTelConfig.sample_ratio must be between 0.0 and 1.0.")


def _scrub_text(text: str, secret_keys: Collection[str]) -> str:
    return str(scrub_value(text, extra_secret_keys=secret_keys))


def _as_attribute(value: Any) -> Any:
    """Write an object as its ``str()``, as OpenTelemetry does; a log line shows its ``repr()``."""
    if value is None or isinstance(value, (str, int, float, Enum)) or is_refused_secret(value):
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace")
    if object_fields(value) is not None:  # a dataclass, model or named tuple
        return value
    if isinstance(value, Mapping):
        return {key: _as_attribute(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return tuple(_as_attribute(item) for item in value)
    kind = type(value)
    if kind.__str__ is object.__str__ and kind.__repr__ is object.__repr__:
        return None  # nothing to read, only an address in memory
    return str(value)


def _scrub_attribute(key: str, value: Any, secret_keys: Collection[str]) -> tuple[str, Any]:
    plain = _as_attribute(value)
    shown = scrub_value(plain, key=key, extra_secret_keys=secret_keys)
    if isinstance(value, (bytes, bytearray)) and shown == plain:
        shown = value
    return _scrub_text(key, secret_keys), shown


def _exception_type(exc: BaseException) -> str:
    kind = type(exc)
    if kind.__module__ == "builtins":
        return kind.__qualname__
    return f"{kind.__module__}.{kind.__qualname__}"


def _set_otel_error_status(span: Any, description: str) -> None:
    set_status = getattr(span, "set_status", None)
    if not callable(set_status):
        return
    try:
        trace_api = importlib.import_module("opentelemetry.trace")
        set_status(trace_api.StatusCode.ERROR, description)
    except ImportError:
        with contextlib.suppress(Exception):
            set_status("ERROR", description)


class _OTelSpanAdapter:
    """Adapts an OpenTelemetry Span (or duck-typed equivalent) to TelemetrySpan.

    Everything it passes on is redacted first, as in a log line.
    """

    __slots__ = ("_recorded_excs", "_secret_keys", "_span")

    def __init__(self, span: Any, secret_keys: Collection[str]) -> None:
        self._span = span
        self._secret_keys = secret_keys
        self._recorded_excs: list[BaseException] = []

    def set_attribute(self, key: str, value: Any) -> None:
        if value is None:
            return
        fn = getattr(self._span, "set_attribute", None)
        if callable(fn):
            fn(*_scrub_attribute(key, value, self._secret_keys))

    def set_error(self, description: str = "") -> None:
        _set_otel_error_status(self._span, _scrub_text(description, self._secret_keys))

    def record_exception(self, exc: BaseException) -> None:
        if any(seen is exc for seen in self._recorded_excs):
            return
        self._recorded_excs.append(exc)
        is_recording = getattr(self._span, "is_recording", None)
        if callable(is_recording) and not is_recording():
            return
        message = _scrub_text(str(exc), self._secret_keys)
        # The span's own ``record_exception()`` would send the message and traceback as they are.
        fn = getattr(self._span, "add_event", None)
        if callable(fn):
            stacktrace = "".join(traceback.format_exception(exc))
            fn(
                "exception",
                attributes={
                    "exception.type": _exception_type(exc),
                    "exception.message": message,
                    "exception.stacktrace": _scrub_text(stacktrace, self._secret_keys),
                    "exception.escaped": "False",
                },
            )
        _set_otel_error_status(self._span, message)


def _build_otel_provider(config: OTelConfig) -> Any:
    """Construct an isolated OpenTelemetry TracerProvider without setting global state."""
    config.validate()
    try:
        resources_mod = importlib.import_module("opentelemetry.sdk.resources")
        trace_mod = importlib.import_module("opentelemetry.sdk.trace")
        export_mod = importlib.import_module("opentelemetry.sdk.trace.export")
        sampling_mod = importlib.import_module("opentelemetry.sdk.trace.sampling")
    except ImportError as exc:
        raise ImportError(_MISSING_OTEL_MSG) from exc

    resource = resources_mod.Resource.create({"service.name": config.service_name})
    # A caller that already decided whether to sample the trace is followed, so that no trace
    # is recorded in part.
    sampler = sampling_mod.ParentBased(sampling_mod.TraceIdRatioBased(float(config.sample_ratio)))
    provider = trace_mod.TracerProvider(resource=resource, sampler=sampler)

    if config.otlp_endpoint:
        try:
            otlp_mod = importlib.import_module(
                "opentelemetry.exporter.otlp.proto.http.trace_exporter"
            )
        except ImportError as exc:
            raise ImportError(_MISSING_OTEL_MSG) from exc
        exporter_kwargs: dict[str, Any] = {"endpoint": config.otlp_endpoint}
        if config.headers:
            exporter_kwargs["headers"] = dict(config.headers)
        exporter = otlp_mod.OTLPSpanExporter(**exporter_kwargs)
        provider.add_span_processor(export_mod.BatchSpanProcessor(exporter))

    return provider


def _build_otel_parent_context(incoming: TraceContext) -> Any | None:
    """Build an OpenTelemetry Context carrying ``incoming`` as a remote parent span."""
    try:
        trace_api = importlib.import_module("opentelemetry.trace")
    except ImportError:
        return None
    current_span = trace_api.get_current_span()
    current_ctx = current_span.get_span_context() if current_span is not None else None
    if current_ctx is not None and getattr(current_ctx, "is_valid", False):
        return None
    remote_ctx = trace_api.SpanContext(
        trace_id=int(incoming.trace_id, 16),
        span_id=int(incoming.span_id, 16),
        is_remote=True,
        trace_flags=trace_api.TraceFlags(int(incoming.trace_flags, 16)),
    )
    return trace_api.set_span_in_context(trace_api.NonRecordingSpan(remote_ctx))


class OTelTracer:
    """Per-App OpenTelemetry TelemetryTracer adapter with graceful flush and shutdown.

    Wraps an isolated ``TracerProvider`` (either passed directly or constructed via
    ``OTelConfig``). Never calls ``opentelemetry.trace.set_tracer_provider()``.

    Span names, attributes and exceptions are redacted as in a log line. ``secret_keys`` adds
    names to the built-in ones; an app adds its ``log_secret_keys``.
    """

    def __init__(
        self,
        provider: Any | None = None,
        *,
        config: OTelConfig | None = None,
        instrumentation_name: str = "karu",
        instrumentation_version: str = "",
        secret_keys: Collection[str] = (),
    ) -> None:
        if provider is not None and config is not None:
            raise ValueError("Pass either 'provider' or 'config' to OTelTracer, not both.")
        if config is not None:
            resolved_provider: Any = _build_otel_provider(config)
            instrumentation_name = config.instrumentation_name or "karu"
            instrumentation_version = config.instrumentation_version
        elif provider is None:
            raise ValueError("OTelTracer requires either 'provider' or 'config'.")
        else:
            resolved_provider = provider
        self._provider: Any = resolved_provider
        self._secret_keys = tuple(secret_keys)
        self._closed = False
        self._tracer: Any = resolved_provider.get_tracer(
            instrumentation_name, instrumentation_version or None
        )

    @classmethod
    def from_config(cls, config: OTelConfig) -> OTelTracer:
        """Create an OTelTracer owning a fresh isolated TracerProvider from ``config``."""
        return cls(config=config)

    def with_secret_keys(self, secret_keys: Collection[str]) -> Self:
        """Return a tracer for the same provider that also hides ``secret_keys``."""
        tracer = copy.copy(self)
        tracer._secret_keys = (*self._secret_keys, *secret_keys)
        return tracer

    @property
    def provider(self) -> Any:
        return self._provider

    @contextlib.asynccontextmanager
    async def start_span(
        self,
        name: str,
        attributes: dict[str, Any] | None = None,
    ) -> AsyncGenerator[TelemetrySpan]:
        keys = self._secret_keys
        name = _scrub_text(name, keys)
        filtered = dict(
            _scrub_attribute(str(k), v, keys)
            for k, v in (attributes or {}).items()
            if v is not None
        )
        incoming = current_trace_context()
        parent_ctx = _build_otel_parent_context(incoming) if incoming is not None else None
        kwargs: dict[str, Any] = {
            "attributes": filtered,
            "record_exception": False,
            "set_status_on_exception": False,
        }
        if parent_ctx is not None:
            kwargs["context"] = parent_ctx
        try:
            cm = self._tracer.start_as_current_span(name, **kwargs)
        except TypeError:
            cm = self._tracer.start_as_current_span(name, attributes=filtered)
        failure: BaseException | None = None
        with cm as raw_span:
            adapter = _OTelSpanAdapter(raw_span, keys)
            try:
                yield adapter
            except BaseException as exc:
                adapter.record_exception(exc)
                failure = exc
        # Raised only here: a tracer that took no ``record_exception=False`` would send it raw.
        if failure is not None:
            try:
                raise failure
            finally:
                del failure  # breaks the cycle with its traceback

    def force_flush(self, timeout_millis: int = 5000) -> bool:
        """Flush buffered spans on the underlying TracerProvider if supported."""
        flush_fn = getattr(self._provider, "force_flush", None)
        if not callable(flush_fn):
            return True
        try:
            return bool(flush_fn(timeout_millis))
        except TypeError:
            return bool(flush_fn())

    def shutdown(self) -> None:
        """Flush and shut down the underlying TracerProvider (idempotent)."""
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self.force_flush()
        shutdown_fn = getattr(self._provider, "shutdown", None)
        if callable(shutdown_fn):
            shutdown_fn()
