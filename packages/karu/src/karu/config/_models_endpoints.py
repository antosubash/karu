"""Configuration and env loaders for the opt-in metrics and OpenAPI endpoints."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = ["MetricsEnvConfig", "OpenAPIEnvConfig", "metrics_from_env", "openapi_from_env"]


@dataclass(frozen=True, slots=True)
class MetricsEnvConfig:
    """Environment configuration for opt-in Prometheus /metrics exposition."""

    enabled: bool = False
    path: str = "/metrics"
    auth_token: SecretStr = field(default_factory=lambda: SecretStr(""))


@dataclass(frozen=True, slots=True)
class OpenAPIEnvConfig:
    """Environment configuration for opt-in OpenAPI 3.1 spec and docs UIs."""

    enabled: bool = False
    title: str = ""
    version: str = "1.0.0"
    path: str = "/openapi.json"
    docs_path: str | None = "/docs"
    scalar_path: str | None = "/scalar"


def metrics_from_env(env: Env, base: MetricsEnvConfig) -> MetricsEnvConfig:
    """Load MetricsEnvConfig from METRICS_ENABLED and METRICS_AUTH_TOKEN."""
    return MetricsEnvConfig(
        enabled=env.bool_("METRICS_ENABLED", base.enabled),
        path=base.path,
        auth_token=env.secret("METRICS_AUTH_TOKEN", ""),
    )


def openapi_from_env(env: Env, base: OpenAPIEnvConfig) -> OpenAPIEnvConfig:
    """Load OpenAPIEnvConfig from OPENAPI_ENABLED (other options live on OpenAPIConfig)."""
    return OpenAPIEnvConfig(
        enabled=env.bool_("OPENAPI_ENABLED", base.enabled),
        title=base.title,
        version=base.version,
        path=base.path,
        docs_path=base.docs_path,
        scalar_path=base.scalar_path,
    )
