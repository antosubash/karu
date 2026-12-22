"""Configuration dataclass for Karu's per-App Prometheus metrics endpoint."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["MetricsConfig"]


@dataclass(frozen=True, slots=True)
class MetricsConfig:
    """Opt-in configuration for per-App Prometheus metrics exposition."""

    path: str = "/metrics"
    enabled: bool = True
    include_http: bool = True
    include_db: bool = True
    include_queue: bool = True
    auth_token: str | None = None
