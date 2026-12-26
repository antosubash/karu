"""Karu — A full-stack, async-first Python web framework."""

__version__ = "0.0.6"

from karu import (
    ai,
    brand,
    config,
    console,
    cookie,
    crypt,
    dates,
    errors,
    feature,
    jsonlib,
    log,
    metrics,
    middleware,
    notification,
    openapi,
    routing,
    search,
    strings,
    testing,
    tracing,
    urls,
    web,
    workflow,
)
from karu._internal.errors import ScopeError, ShutdownError, StartupError
from karu._internal.json import SecretStr
from karu._internal.scope import current_app, current_unit, require_app
from karu.app import App, services_of
from karu.background import background
from karu.brand import Brand
from karu.finish import on_finish, on_finish_for
from karu.metrics import MetricsConfig
from karu.once import once, once_for
from karu.openapi import OpenAPIConfig
from karu.options import Options, Routes
from karu.package import Package, Registrar, builder
from karu.runner import run
from karu.tracing import OTelConfig

__all__ = [
    "App",
    "Brand",
    "MetricsConfig",
    "OTelConfig",
    "OpenAPIConfig",
    "Options",
    "Package",
    "Registrar",
    "Routes",
    "ScopeError",
    "SecretStr",
    "ShutdownError",
    "StartupError",
    "__version__",
    "ai",
    "background",
    "brand",
    "builder",
    "config",
    "console",
    "cookie",
    "crypt",
    "current_app",
    "current_unit",
    "dates",
    "errors",
    "feature",
    "jsonlib",
    "log",
    "metrics",
    "middleware",
    "notification",
    "on_finish",
    "on_finish_for",
    "once",
    "once_for",
    "openapi",
    "require_app",
    "routing",
    "run",
    "search",
    "services_of",
    "strings",
    "testing",
    "tracing",
    "urls",
    "web",
    "workflow",
]
