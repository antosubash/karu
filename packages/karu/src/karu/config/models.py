"""Typed immutable configuration dataclasses and env loader."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from karu._internal.json import SecretStr
from karu._internal.scope import require_app
from karu.config._models_broadcast import (
    BroadcastConfig,
    broadcast_from_env,
    server_workers_from_env,
)
from karu.config._models_endpoints import (
    MetricsEnvConfig,
    OpenAPIEnvConfig,
    metrics_from_env,
    openapi_from_env,
)
from karu.config._models_mail import MailConfig, mail_from_env
from karu.config._models_queue import QueueConfig, queue_from_env
from karu.config._models_redis import RedisConfig, redis_from_env
from karu.config._models_services import (
    AIConfig,
    FeaturesConfig,
    SearchConfig,
    SettingsConfig,
    WorkflowConfig,
    ai_from_env,
    features_from_env,
    search_from_env,
    settings_from_env,
    workflow_from_env,
)
from karu.config._models_storage import FilesystemsConfig, filesystems_from_env
from karu.config._names import normalize_names
from karu.config._paths import anchor_sqlite_url
from karu.config.env import Env

__all__ = [
    "AIConfig",
    "AppConfig",
    "BroadcastConfig",
    "CORSConfig",
    "CacheConfig",
    "Config",
    "DatabaseConfig",
    "FeaturesConfig",
    "FilesystemsConfig",
    "HashingConfig",
    "InertiaConfig",
    "LogConfig",
    "MailConfig",
    "MetricsEnvConfig",
    "OpenAPIEnvConfig",
    "QueueConfig",
    "RedisConfig",
    "SearchConfig",
    "ServerConfig",
    "SessionConfig",
    "SettingsConfig",
    "TracingConfig",
    "ViewsConfig",
    "WorkflowConfig",
    "current",
    "default",
    "from_env",
]

LOG_CHANNELS = ("stderr", "daily", "discard", "null")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL")
LOG_FORMATS = ("json", "console")
LOG_ACCESS_LEVELS = ("info", "debug", "off")
SAME_SITE_MODES = ("lax", "strict", "none")
HASH_DRIVERS = ("argon2id", "argon2", "bcrypt")


def _require_choice(name: str, value: str, choices: tuple[str, ...]) -> None:
    """Refuse a value set in code that ``Env.choice`` would refuse in the environment."""
    if value.lower() not in {choice.lower() for choice in choices}:
        raise ValueError(f"Unsupported {name}: {value!r}. Use one of: {', '.join(choices)}.")


@dataclass(frozen=True, slots=True)
class AppConfig:
    name: str = "Karu"
    env: str = "production"
    debug: bool = False
    url: str = "http://localhost"
    asset_url: str = ""
    key: SecretStr = field(default_factory=lambda: SecretStr(""))
    previous_keys: tuple[SecretStr, ...] = ()
    timezone: str = "UTC"
    locale: str = "en"
    cluster: bool = False


@dataclass(frozen=True, slots=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    body_timeout: float = 60.0
    shutdown_timeout: float = 30.0
    trusted_proxies: tuple[str, ...] = ()
    trusted_headers: tuple[str, ...] = ()
    max_body_bytes: int = 10 * 1024 * 1024
    max_upload_bytes: int = 50 * 1024 * 1024
    workers: int = 1


@dataclass(frozen=True, slots=True)
class CORSConfig:
    allowed_origins: tuple[str, ...] = ()
    allowed_origin_patterns: tuple[str, ...] = ()
    allowed_methods: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
    allowed_headers: tuple[str, ...] = (
        "Content-Type",
        "Authorization",
        "X-CSRF-TOKEN",
        "X-Requested-With",
    )
    exposed_headers: tuple[str, ...] = ()
    allow_credentials: bool = False
    max_age: int = 0


@dataclass(frozen=True, slots=True)
class LogConfig:
    channel: str = "stderr"
    level: str = "INFO"
    path: str = "storage/logs/karu.log"
    days: int = 14
    format: str = ""
    access_level: str = ""

    def __post_init__(self) -> None:
        _require_choice("LogConfig.channel", self.channel, LOG_CHANNELS)
        _require_choice("LogConfig.level", self.level, LOG_LEVELS)
        _require_choice("LogConfig.format", self.format, ("", *LOG_FORMATS))
        _require_choice("LogConfig.access_level", self.access_level, ("", *LOG_ACCESS_LEVELS))


@dataclass(frozen=True, slots=True)
class TracingConfig:
    enabled: bool = False
    service_name: str = "karu"
    endpoint: str = ""
    ignore_incoming_headers: bool = False
    sample_ratio: float = 1.0
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True)
class DatabaseConfig:
    url: SecretStr = field(default_factory=lambda: SecretStr("sqlite+aiosqlite:///storage/karu.db"))
    read_urls: tuple[SecretStr, ...] = ()
    sticky: bool = True
    pool_size: int = 10
    max_overflow: int = 20


@dataclass(frozen=True, slots=True)
class CacheConfig:
    driver: str = "memory"
    prefix: str = "karu_cache"
    url: SecretStr = field(default_factory=lambda: SecretStr(""))
    path: str = "storage/cache"

    def __post_init__(self) -> None:
        normalize_names(self, "driver")


@dataclass(frozen=True, slots=True)
class SessionConfig:
    driver: str = "cookie"
    cookie: str = "karu_session"
    lifetime: float = 7200.0
    secure: bool = True
    http_only: bool = True
    same_site: str = "lax"
    domain: str | None = None
    path: str = "/"
    prefix: str = "karu_sess:"
    files_path: str = "storage/sessions"

    def __post_init__(self) -> None:
        normalize_names(self, "driver")
        _require_choice("SessionConfig.same_site", self.same_site, SAME_SITE_MODES)


@dataclass(frozen=True, slots=True)
class HashingConfig:
    driver: str = "argon2id"
    max_concurrency: int = 4
    time_cost: int = 3
    memory_cost: int = 65536
    parallelism: int = 1
    bcrypt_rounds: int = 12

    def __post_init__(self) -> None:
        normalize_names(self, "driver")
        _require_choice("HashingConfig.driver", self.driver, HASH_DRIVERS)


@dataclass(frozen=True, slots=True)
class ViewsConfig:
    path: str = "resources/views"
    public_path: str = "public"


@dataclass(frozen=True, slots=True)
class InertiaConfig:
    root_view: str = "app"
    ssr_enabled: bool = False
    ssr_url: str = "http://127.0.0.1:13714/render"
    ssr_timeout: float = 2.0
    devtools_hosts: tuple[str, ...] = ()
    encrypt_history: bool | None = None
    """``None`` encrypts the pages of signed-in users."""


@dataclass(frozen=True, slots=True)
class Config:
    app: AppConfig = field(default_factory=AppConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    cors: CORSConfig = field(default_factory=CORSConfig)
    log: LogConfig = field(default_factory=LogConfig)
    tracing: TracingConfig = field(default_factory=TracingConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    redis: RedisConfig = field(default_factory=RedisConfig)
    hashing: HashingConfig = field(default_factory=HashingConfig)
    views: ViewsConfig = field(default_factory=ViewsConfig)
    inertia: InertiaConfig = field(default_factory=InertiaConfig)
    filesystems: FilesystemsConfig = field(default_factory=FilesystemsConfig)
    mail: MailConfig = field(default_factory=MailConfig)
    broadcast: BroadcastConfig = field(default_factory=BroadcastConfig)
    features: FeaturesConfig = field(default_factory=FeaturesConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    metrics: MetricsEnvConfig = field(default_factory=MetricsEnvConfig)
    openapi: OpenAPIEnvConfig = field(default_factory=OpenAPIEnvConfig)
    settings: SettingsConfig = field(default_factory=SettingsConfig)


def default() -> Config:  # framework defaults
    return Config()


def _tracing_headers(env: Env) -> dict[str, str]:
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


def _positive_int(env: Env, key: str, default: int) -> int:
    value = env.int_(key, default)
    if value < 1:
        env.report(f"{key} must be at least 1, got {value}.")
        return default
    return value


def _non_negative_int(env: Env, key: str, default: int) -> int:
    value = env.int_(key, default)
    if value < 0:
        env.report(f"{key} must be 0 or greater, got {value}.")
        return default
    return value


def from_env(env: Env) -> Config:
    """Build a Config from deployment environment variables, collecting parse errors on env."""
    base = Config()
    return Config(
        app=AppConfig(
            name=base.app.name,
            env=env.string("APP_ENV", base.app.env),
            debug=env.bool_("APP_DEBUG", base.app.debug),
            url=env.string("APP_URL", base.app.url),
            asset_url=env.string("ASSET_URL", base.app.asset_url).strip().rstrip("/"),
            key=env.secret("APP_KEY", ""),
            previous_keys=tuple(SecretStr(k) for k in env.list_("APP_PREVIOUS_KEYS")),
            timezone=base.app.timezone,
            locale=base.app.locale,
            cluster=env.bool_("APP_CLUSTER", base.app.cluster),
        ),
        server=ServerConfig(
            host=env.string("SERVER_HOST", base.server.host),
            port=env.int_("SERVER_PORT", base.server.port),
            body_timeout=base.server.body_timeout,
            shutdown_timeout=base.server.shutdown_timeout,
            trusted_proxies=env.list_("TRUSTED_PROXIES", base.server.trusted_proxies),
            trusted_headers=env.list_("TRUSTED_HEADERS", base.server.trusted_headers),
            max_body_bytes=base.server.max_body_bytes,
            max_upload_bytes=base.server.max_upload_bytes,
            workers=server_workers_from_env(env, base.server.workers),
        ),
        cors=CORSConfig(
            allowed_origins=env.list_("CORS_ALLOWED_ORIGINS", base.cors.allowed_origins),
            allowed_origin_patterns=base.cors.allowed_origin_patterns,
            allowed_methods=base.cors.allowed_methods,
            allowed_headers=base.cors.allowed_headers,
            exposed_headers=base.cors.exposed_headers,
            allow_credentials=base.cors.allow_credentials,
            max_age=base.cors.max_age,
        ),
        log=LogConfig(
            channel=env.choice("LOG_CHANNEL", base.log.channel, LOG_CHANNELS),
            level=env.choice("LOG_LEVEL", base.log.level, LOG_LEVELS),
            path=base.log.path,
            days=base.log.days,
            format=base.log.format,
            access_level=base.log.access_level,
        ),
        tracing=TracingConfig(
            enabled=env.bool_("TRACING_ENABLED", base.tracing.enabled),
            service_name=base.tracing.service_name,
            endpoint=env.string("TRACING_ENDPOINT", base.tracing.endpoint),
            ignore_incoming_headers=base.tracing.ignore_incoming_headers,
            sample_ratio=base.tracing.sample_ratio,
            headers=_tracing_headers(env),
        ),
        database=DatabaseConfig(
            url=SecretStr(
                anchor_sqlite_url(env.get("DB_URL", base.database.url.get_secret_value()), env.root)
            ),
            read_urls=tuple(
                SecretStr(anchor_sqlite_url(u, env.root)) for u in env.list_("DB_READ_URLS")
            ),
            sticky=base.database.sticky,
            pool_size=_positive_int(env, "DB_POOL_SIZE", base.database.pool_size),
            max_overflow=_non_negative_int(env, "DB_MAX_OVERFLOW", base.database.max_overflow),
        ),
        cache=CacheConfig(
            driver=env.string("CACHE_DRIVER", base.cache.driver),
            prefix=base.cache.prefix,
            url=env.secret("CACHE_URL", ""),
            path=base.cache.path,
        ),
        session=SessionConfig(
            driver=env.string("SESSION_DRIVER", base.session.driver),
            cookie=base.session.cookie,
            lifetime=base.session.lifetime,
            secure=env.bool_("SESSION_SECURE_COOKIE", base.session.secure),
            http_only=base.session.http_only,
            same_site=base.session.same_site,
            domain=base.session.domain,
            path=base.session.path,
            prefix=base.session.prefix,
            files_path=base.session.files_path,
        ),
        queue=queue_from_env(env, base.queue),
        redis=redis_from_env(env, base.redis),
        hashing=base.hashing,
        views=base.views,
        inertia=InertiaConfig(
            root_view=base.inertia.root_view,
            ssr_enabled=env.bool_("INERTIA_SSR_ENABLED", base.inertia.ssr_enabled),
            ssr_url=env.string("INERTIA_SSR_URL", base.inertia.ssr_url),
            ssr_timeout=base.inertia.ssr_timeout,
            devtools_hosts=base.inertia.devtools_hosts,
            encrypt_history=base.inertia.encrypt_history,
        ),
        filesystems=filesystems_from_env(env),
        mail=mail_from_env(env),
        broadcast=broadcast_from_env(env, base.broadcast),
        features=features_from_env(env, base.features),
        settings=settings_from_env(env, base.settings),
        search=search_from_env(env, base.search),
        workflow=workflow_from_env(env, base.workflow),
        ai=ai_from_env(env, base.ai),
        metrics=metrics_from_env(env, base.metrics),
        openapi=openapi_from_env(env, base.openapi),
    )


def current() -> Config:
    """Return the Config attached to the active UnitScope's App."""
    cfg: Config = require_app("config.current").config
    return cfg
