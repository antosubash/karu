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
    """Load MetricsEnvConfig from METRICS_ENABLED, METRICS_PATH, and METRICS_AUTH_TOKEN."""
    return MetricsEnvConfig(
        enabled=env.bool_("METRICS_ENABLED", base.enabled),
        path=env.string("METRICS_PATH", base.path),
        auth_token=env.secret("METRICS_AUTH_TOKEN", ""),
    )


def openapi_from_env(env: Env, base: OpenAPIEnvConfig) -> OpenAPIEnvConfig:
    """Load OpenAPIEnvConfig from OPENAPI_* env vars."""
    raw_docs = env.get("OPENAPI_DOCS_PATH", base.docs_path or "")
    raw_scalar = env.get("OPENAPI_SCALAR_PATH", base.scalar_path or "")
    return OpenAPIEnvConfig(
        enabled=env.bool_("OPENAPI_ENABLED", base.enabled),
        title=env.string("OPENAPI_TITLE", base.title),
        version=env.string("OPENAPI_VERSION", base.version),
        path=env.string("OPENAPI_PATH", base.path),
        docs_path=raw_docs.strip() or None,
        scalar_path=raw_scalar.strip() or None,
    )
