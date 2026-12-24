"""v0.2.0 typed configuration dataclasses and env loaders."""

from __future__ import annotations

from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu.config.env import Env

__all__ = [
    "AIConfig",
    "FeaturesConfig",
    "MetricsEnvConfig",
    "OpenAPIEnvConfig",
    "SearchConfig",
    "WorkflowConfig",
    "ai_from_env",
    "features_from_env",
    "metrics_from_env",
    "openapi_from_env",
    "search_from_env",
    "tracing_headers_from_env",
    "workflow_from_env",
]


@dataclass(frozen=True, slots=True)
class FeaturesConfig:
    """Configuration for the feature flags store backend."""

    store: str = "memory"


@dataclass(frozen=True, slots=True)
class SearchConfig:
    """Configuration for search engines and optional queued model indexing."""

    driver: str = "null"
    queue: str = ""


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


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    """Configuration for durable workflow persistence and default queue."""

    store: str = "database"
    queue: str = ""


@dataclass(frozen=True, slots=True)
class AIConfig:
    """Default model, conversation storage and tracing detail for ``karu.ai``."""

    model: str = ""
    conversation_store: str = "database"
    trace_content: bool = False


def ai_from_env(env: Env, base: AIConfig) -> AIConfig:
    """Load AIConfig from AI_MODEL, AI_CONVERSATION_STORE, and AI_TRACE_CONTENT."""
    return AIConfig(
        model=env.string("AI_MODEL", base.model),
        conversation_store=env.string("AI_CONVERSATION_STORE", base.conversation_store),
        trace_content=env.bool_("AI_TRACE_CONTENT", base.trace_content),
    )


def features_from_env(env: Env, base: FeaturesConfig) -> FeaturesConfig:
    """Load FeaturesConfig from FEATURE_STORE."""
    return FeaturesConfig(
        store=env.string("FEATURE_STORE", base.store),
    )


def search_from_env(env: Env, base: SearchConfig) -> SearchConfig:
    """Load SearchConfig from SEARCH_DRIVER and SEARCH_QUEUE."""
    return SearchConfig(
        driver=env.string("SEARCH_DRIVER", base.driver),
        queue=env.string("SEARCH_QUEUE", base.queue),
    )


def metrics_from_env(env: Env, base: MetricsEnvConfig) -> MetricsEnvConfig:
    """Load MetricsEnvConfig from METRICS_ENABLED, METRICS_PATH, and METRICS_AUTH_TOKEN."""
    return MetricsEnvConfig(
        enabled=env.bool_("METRICS_ENABLED", base.enabled),
        path=env.string("METRICS_PATH", base.path),
        auth_token=env.secret("METRICS_AUTH_TOKEN", ""),
    )


def openapi_from_env(env: Env, base: OpenAPIEnvConfig) -> OpenAPIEnvConfig:
    """Load OpenAPIEnvConfig from OPENAPI_* env vars."""
    raw_docs = env.string("OPENAPI_DOCS_PATH", base.docs_path or "")
    raw_scalar = env.string("OPENAPI_SCALAR_PATH", base.scalar_path or "")
    return OpenAPIEnvConfig(
        enabled=env.bool_("OPENAPI_ENABLED", base.enabled),
        title=env.string("OPENAPI_TITLE", base.title),
        version=env.string("OPENAPI_VERSION", base.version),
        path=env.string("OPENAPI_PATH", base.path),
        docs_path=raw_docs.strip() or None,
        scalar_path=raw_scalar.strip() or None,
    )


def workflow_from_env(env: Env, base: WorkflowConfig) -> WorkflowConfig:
    """Load WorkflowConfig from WORKFLOW_STORE and WORKFLOW_QUEUE."""
    return WorkflowConfig(
        store=env.string("WORKFLOW_STORE", base.store),
        queue=env.string("WORKFLOW_QUEUE", base.queue),
    )


def tracing_headers_from_env(env: Env) -> dict[str, str]:
    """Parse TRACING_HEADERS (comma-separated ``key=value`` pairs) into a dict."""
    raw = env.string("TRACING_HEADERS", "").strip()
    if not raw:
        return {}
    headers: dict[str, str] = {}
    for idx, entry in enumerate(raw.split(","), start=1):
        part = entry.strip()
        if not part:
            continue
        if "=" not in part:
            env.report(f"Invalid TRACING_HEADERS entry #{idx}: expected 'key=value'.")
            continue
        key, value = part.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            env.report(f"Invalid TRACING_HEADERS entry #{idx}: header name cannot be empty.")
            continue
        headers[clean_key] = value.strip()
    return headers
