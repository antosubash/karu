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
    WorkflowConfig,
    ai_from_env,
    features_from_env,
    search_from_env,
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
    key: SecretStr = field(default_factory=lambda: SecretStr(""))
    previous_keys: tuple[SecretStr, ...] = ()
    timezone: str = "UTC"
    locale: str = "en"


@dataclass(frozen=True, slots=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    body_timeout: float = 60.0
    shutdown_timeout: float = 30.0
    trusted_proxies: tuple[str, ...] = ()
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
    pool_size: int = 5
    max_overflow: int = 10


@dataclass(frozen=True, slots=True)
class CacheConfig:
    driver: str = "memory"
    prefix: str = "karu_cache"
    url: SecretStr = field(default_factory=lambda: SecretStr(""))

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


def from_env(env: Env) -> Config:
    """Build a Config from env, collecting parse errors onto env.errors."""
    base = Config()
    return Config(
        app=AppConfig(
            name=env.string("APP_NAME", base.app.name),
            env=env.string("APP_ENV", base.app.env),
            debug=env.bool_("APP_DEBUG", base.app.debug),
            url=env.string("APP_URL", base.app.url),
            key=env.secret("APP_KEY", ""),
            previous_keys=tuple(SecretStr(k) for k in env.list_("APP_PREVIOUS_KEYS")),
            timezone=env.string("APP_TIMEZONE", base.app.timezone),
            locale=env.string("APP_LOCALE", base.app.locale),
        ),
        server=ServerConfig(
            host=env.string("SERVER_HOST", base.server.host),
            port=env.int_("SERVER_PORT", base.server.port),
            body_timeout=env.duration("SERVER_BODY_TIMEOUT", base.server.body_timeout),
            shutdown_timeout=env.duration("SERVER_SHUTDOWN_TIMEOUT", base.server.shutdown_timeout),
            trusted_proxies=env.list_("TRUSTED_PROXIES", base.server.trusted_proxies),
            max_body_bytes=env.int_("SERVER_MAX_BODY_BYTES", base.server.max_body_bytes),
            max_upload_bytes=env.int_("SERVER_MAX_UPLOAD_BYTES", base.server.max_upload_bytes),
            workers=server_workers_from_env(env, base.server.workers),
        ),
        cors=CORSConfig(
            allowed_origins=env.list_("CORS_ALLOWED_ORIGINS", base.cors.allowed_origins),
            allowed_origin_patterns=env.list_(
                "CORS_ALLOWED_ORIGIN_PATTERNS", base.cors.allowed_origin_patterns
            ),
            allowed_methods=env.list_("CORS_ALLOWED_METHODS", base.cors.allowed_methods),
            allowed_headers=env.list_("CORS_ALLOWED_HEADERS", base.cors.allowed_headers),
            exposed_headers=env.list_("CORS_EXPOSED_HEADERS", base.cors.exposed_headers),
            allow_credentials=env.bool_("CORS_ALLOW_CREDENTIALS", base.cors.allow_credentials),
            max_age=env.int_("CORS_MAX_AGE", base.cors.max_age),
        ),
        log=LogConfig(
            channel=env.choice("LOG_CHANNEL", base.log.channel, LOG_CHANNELS),
            level=env.choice("LOG_LEVEL", base.log.level, LOG_LEVELS),
            path=env.string("LOG_PATH", base.log.path),
            days=env.int_("LOG_DAYS", base.log.days),
            format=env.choice("LOG_FORMAT", base.log.format, LOG_FORMATS),
            access_level=env.choice("LOG_ACCESS_LEVEL", base.log.access_level, LOG_ACCESS_LEVELS),
        ),
        tracing=TracingConfig(
            enabled=env.bool_("TRACING_ENABLED", base.tracing.enabled),
            service_name=env.string("TRACING_SERVICE_NAME", base.tracing.service_name),
            endpoint=env.string("TRACING_ENDPOINT", base.tracing.endpoint),
            ignore_incoming_headers=env.bool_(
                "TRACING_IGNORE_INCOMING_HEADERS", base.tracing.ignore_incoming_headers
            ),
            sample_ratio=env.float_("TRACING_SAMPLE_RATIO", base.tracing.sample_ratio),
            headers=_tracing_headers(env),
        ),
        database=DatabaseConfig(
            url=SecretStr(
                anchor_sqlite_url(env.get("DB_URL", base.database.url.get_secret_value()), env.root)
            ),
            read_urls=tuple(
                SecretStr(anchor_sqlite_url(u, env.root)) for u in env.list_("DB_READ_URLS")
            ),
            sticky=env.bool_("DB_STICKY", base.database.sticky),
            pool_size=env.int_("DB_POOL_SIZE", base.database.pool_size),
            max_overflow=env.int_("DB_MAX_OVERFLOW", base.database.max_overflow),
        ),
        cache=CacheConfig(
            driver=env.string("CACHE_DRIVER", base.cache.driver),
            prefix=env.get("CACHE_PREFIX", base.cache.prefix),
            url=env.secret("CACHE_URL", ""),
        ),
        session=SessionConfig(
            driver=env.string("SESSION_DRIVER", base.session.driver),
            cookie=env.string("SESSION_COOKIE", base.session.cookie),
            lifetime=env.duration("SESSION_LIFETIME", base.session.lifetime),
            secure=env.bool_("SESSION_SECURE_COOKIE", base.session.secure),
            http_only=env.bool_("SESSION_HTTP_ONLY", base.session.http_only),
            same_site=env.choice("SESSION_SAME_SITE", base.session.same_site, SAME_SITE_MODES),
            domain=env.string("SESSION_DOMAIN", "") or None,
            path=env.string("SESSION_PATH", base.session.path),
            prefix=env.get("SESSION_PREFIX", base.session.prefix),
        ),
        queue=queue_from_env(env, base.queue),
        redis=redis_from_env(env, base.redis),
        hashing=HashingConfig(
            driver=env.choice("HASH_DRIVER", base.hashing.driver, HASH_DRIVERS),
            max_concurrency=env.int_("HASH_MAX_CONCURRENCY", base.hashing.max_concurrency),
            time_cost=env.int_("HASH_TIME_COST", base.hashing.time_cost),
            memory_cost=env.int_("HASH_MEMORY_COST", base.hashing.memory_cost),
            parallelism=env.int_("HASH_PARALLELISM", base.hashing.parallelism),
            bcrypt_rounds=env.int_("HASH_BCRYPT_ROUNDS", base.hashing.bcrypt_rounds),
        ),
        views=ViewsConfig(
            path=env.string("VIEWS_PATH", base.views.path),
            public_path=env.string("PUBLIC_PATH", base.views.public_path),
        ),
        inertia=InertiaConfig(
            root_view=env.string("INERTIA_ROOT_VIEW", base.inertia.root_view),
            ssr_enabled=env.bool_("INERTIA_SSR_ENABLED", base.inertia.ssr_enabled),
            ssr_url=env.string("INERTIA_SSR_URL", base.inertia.ssr_url),
            ssr_timeout=env.duration("INERTIA_SSR_TIMEOUT", base.inertia.ssr_timeout),
            devtools_hosts=env.list_("INERTIA_DEVTOOLS_HOSTS", base.inertia.devtools_hosts),
            encrypt_history=(
                env.bool_("INERTIA_ENCRYPT_HISTORY")
                if env.get("INERTIA_ENCRYPT_HISTORY", "").strip()
                else base.inertia.encrypt_history
            ),
        ),
        filesystems=filesystems_from_env(env),
        mail=mail_from_env(env),
        broadcast=broadcast_from_env(env, base.broadcast),
        features=features_from_env(env, base.features),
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
