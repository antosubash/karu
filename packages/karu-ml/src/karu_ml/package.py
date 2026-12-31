"""Karu package integration for karu-ml using only Karu's public API."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import karu
from karu import Registrar

from karu_ml.registry import MLModels, ModelRegistry, ModelSpec

__all__ = ["MLPackage"]


@dataclass(frozen=True, slots=True)
class MLPackage:
    """Register ML models, lifecycle hooks, and readiness checks on a Karu App.

    Add with ``Options(packages=(MLPackage(models=(...)),))``.
    """

    models: Sequence[ModelSpec[Any, Any]] = ()
    """Model specifications to register on this application's ``ModelRegistry``."""

    shutdown_timeout: float = 5.0
    """Maximum seconds to wait for in-flight inference leases and pools to drain on shutdown."""

    def register(self, r: Registrar) -> None:
        models_builder = karu.builder(r, MLModels)
        for spec in self.models:
            models_builder.register(spec)

        registry = ModelRegistry(
            models_builder,
            env=r.env,
            shutdown_timeout=self.shutdown_timeout,
        )
        r.services(registry)

        async def _on_startup() -> None:
            app = karu.require_app("karu_ml.startup")
            registry.bind_app(app)
            await registry.startup(serving=app.serving)

        async def _on_shutdown() -> None:
            await registry.shutdown(timeout=self.shutdown_timeout)

        r.on_startup(_on_startup)
        r.on_shutdown(_on_shutdown)
        r.readiness_check("ml", registry.check_readiness)
