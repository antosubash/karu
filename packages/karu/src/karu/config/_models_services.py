"""Configuration and env loaders for feature flags, search, workflows and AI."""

from __future__ import annotations

from dataclasses import dataclass

from karu.config._names import normalize_names
from karu.config.env import Env

__all__ = [
    "AIConfig",
    "FeaturesConfig",
    "SearchConfig",
    "SettingsConfig",
    "WorkflowConfig",
    "ai_from_env",
    "features_from_env",
    "search_from_env",
    "settings_from_env",
    "workflow_from_env",
]


@dataclass(frozen=True, slots=True)
class FeaturesConfig:
    """Configuration for the feature flags store backend."""

    store: str = "memory"

    def __post_init__(self) -> None:
        normalize_names(self, "store")


@dataclass(frozen=True, slots=True)
class SettingsConfig:
    """Configuration for the runtime settings store backend."""

    store: str = "memory"

    def __post_init__(self) -> None:
        normalize_names(self, "store")


@dataclass(frozen=True, slots=True)
class SearchConfig:
    """Configuration for search engines and optional queued model indexing."""

    driver: str = "null"
    queue: str = ""

    def __post_init__(self) -> None:
        normalize_names(self, "driver")


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    """Configuration for durable workflow persistence and default queue."""

    store: str = "database"
    queue: str = ""

    def __post_init__(self) -> None:
        normalize_names(self, "store")


@dataclass(frozen=True, slots=True)
class AIConfig:
    """Default models, conversation storage and tracing detail for ``karu.ai``."""

    model: str = ""
    embedding_model: str = ""
    conversation_store: str = "database"
    trace_content: bool = False
    #: Seconds one request to a model may take, streaming included; ``0`` sets no limit.
    timeout: float = 100.0

    def __post_init__(self) -> None:
        normalize_names(self, "conversation_store")


def ai_from_env(env: Env, base: AIConfig) -> AIConfig:
    """Load AIConfig from AI_CONVERSATION_STORE (other AI options are runtime settings)."""
    return AIConfig(
        model=base.model,
        embedding_model=base.embedding_model,
        conversation_store=env.string("AI_CONVERSATION_STORE", base.conversation_store),
        trace_content=base.trace_content,
        timeout=base.timeout,
    )


def features_from_env(env: Env, base: FeaturesConfig) -> FeaturesConfig:
    """Load FeaturesConfig from FEATURE_STORE."""
    return FeaturesConfig(
        store=env.string("FEATURE_STORE", base.store),
    )


def settings_from_env(env: Env, base: SettingsConfig) -> SettingsConfig:
    """Load SettingsConfig from SETTINGS_STORE."""
    return SettingsConfig(
        store=env.string("SETTINGS_STORE", base.store),
    )


def search_from_env(env: Env, base: SearchConfig) -> SearchConfig:
    """Load SearchConfig from SEARCH_DRIVER."""
    return SearchConfig(
        driver=env.string("SEARCH_DRIVER", base.driver),
        queue=base.queue,
    )


def workflow_from_env(env: Env, base: WorkflowConfig) -> WorkflowConfig:
    """Load WorkflowConfig from WORKFLOW_STORE."""
    return WorkflowConfig(
        store=env.string("WORKFLOW_STORE", base.store),
        queue=base.queue,
    )
