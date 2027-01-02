"""Declarative application and route configuration dataclasses for Karu."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from karu._internal.protocols import Package, TelemetryTracer
from karu.config.env import Env
from karu.config.models import Config, CORSConfig
from karu.log.logger import LogHandler
from karu.middleware.base import MiddlewareStacks
from karu.middleware.cors import HandleCORS
from karu.routing.router import Router
from karu.web.errors import Errors

if TYPE_CHECKING:
    from pydantic_ai.conversation_store import ConversationStore
    from pydantic_ai.embeddings import EmbeddingModel
    from pydantic_ai.models import Model

    from karu.audit.types import AuditConfig, AuditStore
    from karu.brand.models import Brand
    from karu.feature.types import FeatureDefinition, FeatureStore
    from karu.metrics.config import MetricsConfig
    from karu.notification.types import NotificationChannel
    from karu.openapi.config import OpenAPIConfig
    from karu.pwa.config import PWA
    from karu.search.types import SearchEngine
    from karu.settings.types import Setting, SettingStore
    from karu.tracing.otel import OTelConfig
    from karu.verify.types import VerifyConfig
    from karu.view.engine import ViewEngine
    from karu.workflow.store import WorkflowStore

type RouteHook = Callable[[Router, Config], Any] | Callable[[Router], Any]
type ConfigureHook = Callable[[Config, Env], Config | None]
type MiddlewareHook = Callable[[MiddlewareStacks, Config], Any] | Callable[[MiddlewareStacks], Any]
type RegisterHook = Callable[[Any], Any]
type ViewsHook = Callable[[ViewEngine], Any]

__all__ = [
    "ConfigureHook",
    "MiddlewareHook",
    "Options",
    "RegisterHook",
    "RouteHook",
    "Routes",
    "ViewsHook",
]


@dataclass(frozen=True, slots=True)
class Routes:
    """Declarative route stack registration callbacks and health/readiness check paths."""

    web: RouteHook | None = None
    api: RouteHook | None = None
    bare: RouteHook | None = None
    api_prefix: str = "/api"
    health: str | None = "/up"
    ready: str | None = None


@dataclass(frozen=True, slots=True)
class Options:
    """Top-level configuration passed to App(options) or karu.run(options).

    Note: ``Options.db`` and ``App.db`` hold the runtime ``DB`` handle, whereas
    the ``Config`` passed to ``configure(cfg, env)`` stores database settings
    on ``cfg.database`` (``DatabaseConfig``).

    ``base_path`` is the application root: when ``env`` is ``None`` the ``.env`` file is
    read from it (instead of walking up from the current directory), and relative SQLite
    paths resolve against it. ``karu.run()`` defaults it to the entry script's project.
    """

    config: Config | None = None
    configure: ConfigureHook | None = None
    env: Env | None = None
    base_path: str | Path | None = None
    packages: Sequence[Package] = ()
    routes: Routes = field(default_factory=Routes)
    middleware: MiddlewareHook | None = None
    asgi_middleware: Sequence[Any] = ()
    commands: Sequence[Any] = ()
    logger: Any = None
    log_handler: LogHandler | Sequence[LogHandler] | None = None
    errors: Errors | None = None
    services: Sequence[Any] = ()
    register: RegisterHook | None = None
    tracer: TelemetryTracer | OTelConfig | None = None
    cors: HandleCORS | CORSConfig | None = None
    db: Any = None
    db_password: Any = None
    query_listeners: Sequence[Any] = ()
    migrations: Sequence[Any] = ()
    schema_dump: str | None = None
    listeners: Sequence[Any] = ()
    jobs: Sequence[Any] = ()
    ticks: Sequence[Any] = ()
    schedule: Callable[..., Any] | None = None
    queue_connections: Mapping[str, Any] = field(default_factory=dict)
    seeders: Sequence[Any] = ()
    redis_urls: Mapping[str, str] = field(default_factory=dict)
    cache_stores: (
        Mapping[str, Any]
        | Callable[[Any], Mapping[str, Any]]
        | Callable[[], Mapping[str, Any]]
        | None
    ) = None
    session_store: Any = None
    users: Any = None
    social_providers: (
        Mapping[str, Any]
        | Callable[[Config], Mapping[str, Any]]
        | Callable[[Config, Env], Mapping[str, Any]]
    ) = field(default_factory=dict)
    password_rule: Any = None
    brand: Brand | Callable[[Config], Brand] | None = None
    pwa: PWA | Callable[[Config], PWA | None] | None = None
    head: Any = None
    inertia_version: Any = None
    inertia_ssr: Any = None
    views_path: str | Path | None = None
    public_path: str | Path | None = None
    locales_path: str | Path | None = None
    disks: Mapping[str, Any] = field(default_factory=dict)
    storage_drivers: Mapping[str, Any] = field(default_factory=dict)
    mailers: Mapping[str, Any] = field(default_factory=dict)
    http_client: Any = None
    log_secret_keys: tuple[str, ...] = ()
    log_extra_processors: Sequence[Any] = ()
    configure_views: ViewsHook | None = None
    openapi: OpenAPIConfig | None = None
    metrics: MetricsConfig | None = None
    features: Mapping[str, FeatureDefinition] | None = None
    feature_store: FeatureStore | Callable[[Any], FeatureStore] | None = None
    notification_channels: Mapping[str, NotificationChannel] = field(default_factory=dict)
    search_engine: SearchEngine | Callable[[Any], SearchEngine] | None = None
    searchable_models: Sequence[type[Any]] | None = None
    workflows: Sequence[type[Any]] | None = None
    workflow_store: WorkflowStore | Callable[[Any], WorkflowStore] | None = None
    ai_model: Model | str | Callable[[Any], Model | str] | None = None
    ai_conversation_store: ConversationStore | Callable[[Any], ConversationStore] | None = None
    settings: Sequence[Setting[Any]] = ()
    settings_store: SettingStore | Callable[[Any], SettingStore] | None = None
    verify: VerifyConfig | None = None
    audit: AuditConfig | bool | None = None
    audit_store: AuditStore | Callable[[Any], AuditStore] | None = None
    ai_embedding_model: EmbeddingModel | str | Callable[[Any], EmbeddingModel | str] | None = None
