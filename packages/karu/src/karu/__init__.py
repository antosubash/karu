"""Karu — A full-stack, async-first Python web framework."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

__version__ = "0.0.11"

if TYPE_CHECKING:
    from karu import (
        ai,
        audit,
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
        pwa,
        routing,
        search,
        settings,
        strings,
        testing,
        tracing,
        urls,
        verify,
        web,
        workflow,
    )
    from karu._internal.errors import ScopeError, ShutdownError, StartupError
    from karu._internal.json import SecretStr
    from karu._internal.scope import current_app, current_unit, require_app
    from karu.app import App, services_of
    from karu.audit import AuditConfig
    from karu.brand import Brand
    from karu.finish import on_finish, on_finish_for
    from karu.metrics import MetricsConfig
    from karu.openapi import OpenAPIConfig
    from karu.options import Options, Routes
    from karu.package import Package, Registrar, builder
    from karu.runner import run
    from karu.tracing import OTelConfig
    from karu.verify import VerifyConfig

from karu.background import background
from karu.once import once, once_for

_LAZY_SUBMODULES: frozenset[str] = frozenset(
    {
        "ai",
        "audit",
        "brand",
        "config",
        "console",
        "cookie",
        "crypt",
        "dates",
        "errors",
        "feature",
        "jsonlib",
        "log",
        "metrics",
        "middleware",
        "notification",
        "openapi",
        "pwa",
        "routing",
        "search",
        "settings",
        "strings",
        "testing",
        "tracing",
        "urls",
        "verify",
        "web",
        "workflow",
    }
)

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "App": ("karu.app", "App"),
    "AuditConfig": ("karu.audit", "AuditConfig"),
    "Brand": ("karu.brand", "Brand"),
    "MetricsConfig": ("karu.metrics", "MetricsConfig"),
    "OTelConfig": ("karu.tracing", "OTelConfig"),
    "OpenAPIConfig": ("karu.openapi", "OpenAPIConfig"),
    "Options": ("karu.options", "Options"),
    "Package": ("karu.package", "Package"),
    "Registrar": ("karu.package", "Registrar"),
    "Routes": ("karu.options", "Routes"),
    "ScopeError": ("karu._internal.errors", "ScopeError"),
    "SecretStr": ("karu._internal.json", "SecretStr"),
    "ShutdownError": ("karu._internal.errors", "ShutdownError"),
    "StartupError": ("karu._internal.errors", "StartupError"),
    "VerifyConfig": ("karu.verify.types", "VerifyConfig"),
    "builder": ("karu.package", "builder"),
    "current_app": ("karu._internal.scope", "current_app"),
    "current_unit": ("karu._internal.scope", "current_unit"),
    "on_finish": ("karu.finish", "on_finish"),
    "on_finish_for": ("karu.finish", "on_finish_for"),
    "require_app": ("karu._internal.scope", "require_app"),
    "run": ("karu.runner", "run"),
    "services_of": ("karu.app", "services_of"),
}

__all__ = [
    "App",
    "AuditConfig",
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
    "VerifyConfig",
    "__version__",
    "ai",
    "audit",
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
    "pwa",
    "require_app",
    "routing",
    "run",
    "search",
    "services_of",
    "settings",
    "strings",
    "testing",
    "tracing",
    "urls",
    "verify",
    "web",
    "workflow",
]

if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        if name in _LAZY_SUBMODULES:
            module = importlib.import_module(f"karu.{name}")
            globals()[name] = module
            return module
        if (target := _LAZY_ATTRS.get(name)) is not None:
            module_name, attr_name = target
            value = getattr(importlib.import_module(module_name), attr_name)
            globals()[name] = value
            return value
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
