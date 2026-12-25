"""Tracer selection from ``Options.tracer`` and ``TRACING_*``, and its lifecycle on App."""

from __future__ import annotations

import contextlib
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from karu._internal.errors import StartupError
from karu._internal.protocols import NoOpTracer, TelemetryTracer

if TYPE_CHECKING:
    from karu.config.models import Config
    from karu.options import Options
    from karu.tracing.otel import OTelConfig

__all__ = ["build_tracer", "resolve_tracer_config", "restart_tracer", "stop_tracer"]


def resolve_tracer_config(
    opts: Options, cfg: Config, errors: list[Exception]
) -> OTelConfig | TelemetryTracer:
    """Return the tracer the app was given, or the valid config to build its own from."""
    if opts.tracer is None and not cfg.tracing.enabled:
        return NoOpTracer()
    from karu.tracing.otel import OTelConfig

    config = opts.tracer
    if config is None:
        config = OTelConfig(
            service_name=cfg.tracing.service_name,
            otlp_endpoint=cfg.tracing.endpoint or None,
            headers=cfg.tracing.headers,
            sample_ratio=cfg.tracing.sample_ratio,
        )
    if isinstance(config, OTelConfig):
        try:
            config.validate()
        except ValueError as exc:
            errors.append(exc)
    return config


def build_tracer(
    source: OTelConfig | TelemetryTracer, secret_keys: Collection[str]
) -> TelemetryTracer:
    """Return ``source`` itself, or a new tracer when it is a config.

    An ``OTelTracer`` also hides ``secret_keys``; one that was given is copied for that.
    """
    from karu.tracing.otel import OTelConfig, OTelTracer

    if isinstance(source, OTelConfig):
        try:
            tracer: TelemetryTracer = OTelTracer.from_config(source)
        except (ImportError, ValueError) as exc:
            raise StartupError([exc]) from exc
    else:
        tracer = source
    if secret_keys and isinstance(tracer, OTelTracer):
        return tracer.with_secret_keys(secret_keys)
    return tracer


def stop_tracer(app: Any) -> None:
    """Shut down a tracer the app built; only flush one it was given, which others may use."""
    from karu.tracing.otel import OTelConfig

    app._tracer_stopped = isinstance(app._tracer_source, OTelConfig)
    stop = getattr(app.tracer, "shutdown" if app._tracer_stopped else "force_flush", None)
    if callable(stop):
        with contextlib.suppress(Exception):
            stop()


def restart_tracer(app: Any) -> None:
    """Build a new tracer when the app starts again after ``stop_tracer`` shut its own down."""
    if app._tracer_stopped:
        app.tracer = build_tracer(app._tracer_source, app.options.log_secret_keys)
        app._tracer_stopped = False
