"""Boot checks, lazy builders and App mixin for storage, mail, HTTP, notifications, search, AI
and feature flags."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from karu._boot_lifecycle import log_app_warning
from karu._internal.callables import resolve_option_or_factory
from karu._internal.choices import one_of
from karu._internal.clock import AppClockProxy
from karu._internal.errors import StartupError
from karu._internal.fs import resolve_app_dir
from karu._internal.redis_config import check_connection

if TYPE_CHECKING:
    from karu.ai.manager import AIManager
    from karu.config._models_storage import FilesystemsConfig
    from karu.feature.manager import FeatureManager
    from karu.httpclient.client import Client
    from karu.mail.manager import Mailer
    from karu.notification.manager import NotificationManager
    from karu.notification.push.manager import PushManager
    from karu.search.manager import SearchManager
    from karu.settings.manager import SettingsManager
    from karu.storage.manager import StorageManager
    from karu.storage.s3 import S3Config

_logger = logging.getLogger("karu.runtime")
_BUILTIN_SESSION_DRIVERS = frozenset({"cookie", "database", "memory", "file", "redis"})
_BUILTIN_MAILERS = frozenset({"log", "discard", "memory", "smtp"})
_BUILTIN_FILESYSTEM_DISKS = frozenset({"local", "public", "memory", "s3"})
_BUILTIN_FEATURE_STORES = frozenset({"memory", "database"})
_BUILTIN_SETTINGS_STORES = frozenset({"memory", "database"})
_BUILTIN_SEARCH_DRIVERS = frozenset({"null", "memory", "database", "pgvector"})
_BUILTIN_AI_STORES = frozenset({"memory", "database"})

__all__ = [
    "ServicesAppMixin",
    "build_feature_manager",
    "build_mail",
    "build_notifications",
    "build_search",
    "build_settings_manager",
    "build_storage",
    "init_services_state",
    "shutdown_services",
    "validate_services_config",
]


def _resolve_backend_name(raw: str, custom: set[str], builtins: frozenset[str]) -> str:
    name = raw.strip()
    return name if name in custom or name.lower() not in builtins else name.lower()


def _s3_config(cfg: FilesystemsConfig, **changes: Any) -> S3Config:
    from karu.storage.s3 import S3Config

    return S3Config(
        bucket=cfg.s3_bucket.strip(),
        endpoint=cfg.s3_endpoint.strip() or None,
        region=cfg.s3_region.strip() or "us-east-1",
        access_key_id=cfg.s3_access_key.strip(),
        secret_access_key=cfg.s3_secret_key,
        session_token=cfg.s3_session_token,
        allow_http=cfg.s3_allow_http,
        force_path_style=cfg.s3_force_path_style,
        connect_timeout=cfg.s3_connect_timeout,
        timeout=cfg.s3_timeout,
        **changes,
    )


def _public_s3_config(cfg: FilesystemsConfig) -> S3Config:
    """The public disk in the bucket: its URL setting is a CDN address if it has a host."""
    url = cfg.public_url if "://" in cfg.public_url else ""
    return _s3_config(
        cfg,
        prefix=cfg.s3_public_prefix.strip().strip("/"),
        public=True,
        public_url=url,
        cache_control=cfg.public_cache_control,
    )


def _validate_search_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    driver = cfg.search.driver
    if opts.search_engine is None and driver not in _BUILTIN_SEARCH_DRIVERS:
        errors.append(
            ValueError(
                f"Unsupported SEARCH_DRIVER: {driver!r}. "
                f"Use one of: {one_of(_BUILTIN_SEARCH_DRIVERS)}."
            )
        )
    models = (*registrar.searchable_items, *(opts.searchable_models or ()))
    if not models:
        return
    from karu.search.manager import SearchManager

    manager = SearchManager()
    for model_cls in models:
        try:
            manager.register_model(model_cls)
        except Exception as exc:  # searchable_as() is the app's code
            errors.append(exc)


def _validate_ai_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.ai_conversation_store is None:
        store = cfg.ai.conversation_store
        if store not in _BUILTIN_AI_STORES:
            errors.append(
                ValueError(
                    f"Unsupported AI_CONVERSATION_STORE: {store!r}. "
                    f"Use one of: {one_of(_BUILTIN_AI_STORES)}."
                )
            )
    if not 0 <= cfg.ai.timeout < float("inf"):
        errors.append(ValueError(f"AI_TIMEOUT must be 0 or more seconds, got {cfg.ai.timeout}."))
    if isinstance(opts.ai_model, str):
        setting, model = "Options.ai_model", opts.ai_model.strip()
    else:
        setting, model = "AI_MODEL", str(cfg.ai.model).strip() if opts.ai_model is None else ""
    if isinstance(opts.ai_embedding_model, str):
        emb_setting, emb_model = "Options.ai_embedding_model", opts.ai_embedding_model.strip()
    else:
        emb_setting = "AI_EMBEDDING_MODEL"
        emb_model = str(cfg.ai.embedding_model).strip() if opts.ai_embedding_model is None else ""
    if not model and not emb_model:
        return
    import importlib.util

    has_pydantic_ai = importlib.util.find_spec("pydantic_ai") is not None
    if model:
        if not has_pydantic_ai:
            errors.append(ValueError(f"{setting} is set, but `karu[ai]` is not installed."))
        elif model != "test":
            from karu.ai.providers import check_model_name

            if problem := check_model_name(model):
                errors.append(ValueError(f"{setting} {problem}"))
    if emb_model:
        if not has_pydantic_ai:
            errors.append(ValueError(f"{emb_setting} is set, but `karu[ai]` is not installed."))
        elif emb_model != "test":
            from karu.ai.providers import check_embedding_model_name

            if problem := check_embedding_model_name(emb_model):
                errors.append(ValueError(f"{emb_setting} {problem}"))


def validate_services_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    """Validate the session, mail, storage, feature, search and AI settings at boot."""
    if opts.session_store is None:
        session_driver = cfg.session.driver
        if session_driver not in _BUILTIN_SESSION_DRIVERS:
            errors.append(
                ValueError(
                    f"Unsupported SESSION_DRIVER: {session_driver!r}. "
                    f"Use one of: {one_of(_BUILTIN_SESSION_DRIVERS)}."
                )
            )
        elif session_driver == "redis":
            check_connection("session", opts, cfg, errors)

    custom_mailers = set(registrar.mailer_items) | set(opts.mailers or ())
    mailer = _resolve_backend_name(str(cfg.mail.mailer), custom_mailers, _BUILTIN_MAILERS)
    if mailer not in _BUILTIN_MAILERS and mailer not in custom_mailers:
        errors.append(
            ValueError(
                f"Unsupported MAIL_MAILER: {mailer!r}. "
                f"Use one of: {one_of(_BUILTIN_MAILERS | custom_mailers)}."
            )
        )

    custom_disks = set(registrar.disk_items) | set(opts.disks or ())
    disk = _resolve_backend_name(
        str(cfg.filesystems.default), custom_disks, _BUILTIN_FILESYSTEM_DISKS
    )
    if disk not in _BUILTIN_FILESYSTEM_DISKS and disk not in custom_disks:
        errors.append(
            ValueError(
                f"Unsupported FILESYSTEM_DISK: {disk!r}. "
                f"Use one of: {one_of(_BUILTIN_FILESYSTEM_DISKS | custom_disks)}."
            )
        )
    elif disk == "s3" and "s3" not in custom_disks and not cfg.filesystems.s3_bucket.strip():
        errors.append(ValueError("FILESYSTEM_DISK is 's3' but S3_BUCKET is not configured."))
    wants_bucket = cfg.filesystems.public_driver == "s3" and "public" not in custom_disks
    if wants_bucket and not cfg.filesystems.s3_bucket.strip():
        errors.append(ValueError("STORAGE_PUBLIC_DRIVER is 's3' but S3_BUCKET is not set."))
    if cfg.filesystems.s3_bucket.strip() and "s3" not in custom_disks:
        try:
            _s3_config(cfg.filesystems)
        except ValueError as exc:
            errors.append(exc)

    merged_drivers = {**registrar.storage_driver_items, **(opts.storage_drivers or {})}
    all_drivers = {str(k).strip() for k in merged_drivers if str(k).strip()}
    for drv_name, factory in (opts.storage_drivers or {}).items():
        if not str(drv_name).strip():
            errors.append(ValueError("Storage driver name must be a non-empty string."))
        elif not callable(factory):
            errors.append(TypeError(f"Storage driver {drv_name!r} must be callable."))
    from karu.storage.manager import CustomDisk

    for disk_name, disk_obj in {**registrar.disk_items, **(opts.disks or {})}.items():
        if isinstance(disk_obj, CustomDisk) and disk_obj.driver.strip() not in all_drivers:
            errors.append(
                ValueError(
                    f"Storage disk {disk_name!r} uses unregistered storage driver "
                    f"{disk_obj.driver!r}."
                )
            )

    if opts.feature_store is None:
        feature_store = cfg.features.store
        if feature_store not in _BUILTIN_FEATURE_STORES:
            errors.append(
                ValueError(
                    f"Unsupported FEATURE_STORE: {feature_store!r}. "
                    f"Use one of: {one_of(_BUILTIN_FEATURE_STORES)}."
                )
            )
    if opts.settings_store is None:
        settings_store = cfg.settings.store
        if settings_store not in _BUILTIN_SETTINGS_STORES:
            errors.append(
                ValueError(
                    f"Unsupported SETTINGS_STORE: {settings_store!r}. "
                    f"Use one of: {one_of(_BUILTIN_SETTINGS_STORES)}."
                )
            )
    _validate_search_config(opts, cfg, registrar, errors)
    _validate_ai_config(opts, cfg, errors)


def init_services_state(app: Any, registrar: Any) -> None:
    """Attach the disks, mailers, channels and lazy state onto App."""
    disks: dict[str, Any] = dict(registrar.disk_items)
    if app.options.disks:
        disks.update(app.options.disks)
    storage_drivers: dict[str, Any] = dict(registrar.storage_driver_items)
    if app.options.storage_drivers:
        storage_drivers.update(app.options.storage_drivers)
    mailers: dict[str, Any] = dict(registrar.mailer_items)
    if app.options.mailers:
        mailers.update(app.options.mailers)
    notif_channels: dict[str, Any] = dict(registrar.notification_channel_items)
    if app.options.notification_channels:
        notif_channels.update(app.options.notification_channels)
    searchable_models: list[type[Any]] = list(registrar.searchable_items)
    if app.options.searchable_models:
        searchable_models.extend(app.options.searchable_models)
    if disks:
        from karu.storage._served_disk import name_disk
        from karu.storage.manager import CustomDisk

        for name, disk in disks.items():
            if not isinstance(disk, CustomDisk):
                name_disk(disk, name)
    app._disks = disks
    app._storage_drivers = storage_drivers
    app._mailers = mailers
    app._notification_channels = notif_channels
    app._searchable_models = tuple(searchable_models)
    app._storage = None
    app._mail = None
    app._notifications = None
    app._push = None
    app._search = None
    app._ai = None
    app._http = None
    app._features = None
    app._settings = None
    app._audit = None
    if app._searchable_models:
        from karu.search.sync import wire_searchable_models

        wire_searchable_models(app)


def check_storage_mounts(app: Any, router: Any) -> None:
    """Refuse a mounted private disk whose URLs the route can't accept, and warn about public."""
    if not any(hasattr(route.handler, "__karu_storage_mount__") for route in router.routes):
        return
    from karu.storage.routes import check_storage_mounts as check

    errors, warnings = check(app, router.routes)
    if errors:
        raise StartupError(errors)
    for warning in warnings:
        log_app_warning(app.logger, "storage.url_mismatch", warning)


def build_storage(app: Any) -> Any:
    """Create the per-App StorageManager lazily from FilesystemsConfig and overrides."""
    from karu.storage.local import LocalDisk
    from karu.storage.manager import StorageManager
    from karu.storage.memory import MemoryDisk
    from karu.storage.s3 import S3Disk
    from karu.storage.signing import split_storage_url

    cfg = app.config.filesystems
    clock_proxy = AppClockProxy(app)
    disks: dict[str, Any] = {}

    if "local" not in app._disks:
        base_url, url_prefix = split_storage_url(cfg.local_url)
        disks["local"] = LocalDisk(
            resolve_app_dir(app, cfg.local_root),
            name="local",
            public=False,
            url_prefix=url_prefix,
            base_url=base_url,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if "public" not in app._disks and cfg.public_driver == "s3":
        disks["public"] = S3Disk(_public_s3_config(cfg), clock=clock_proxy)
    elif "public" not in app._disks:
        base_url, url_prefix = split_storage_url(cfg.public_url)
        disks["public"] = LocalDisk(
            resolve_app_dir(app, cfg.public_root),
            name="public",
            public=True,
            url_prefix=url_prefix,
            base_url=base_url,
            encrypter=app.encrypter,
            clock=clock_proxy,
            cache_control=cfg.public_cache_control,
        )
    if "memory" not in app._disks:
        disks["memory"] = MemoryDisk(
            name="memory",
            public=False,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if cfg.s3_bucket.strip() and "s3" not in app._disks:
        disks["s3"] = S3Disk(
            _s3_config(cfg),
            clock=clock_proxy,
        )
    disks.update(app._disks)
    default_disk = _resolve_backend_name(
        str(cfg.default), set(app._disks), _BUILTIN_FILESYSTEM_DISKS
    )
    return StorageManager(default=default_disk, disks=disks, drivers=app._storage_drivers)


def build_mail(app: Any) -> Any:
    """Create the per-App Mailer lazily from MailConfig and registered overrides."""
    from karu.mail.manager import Mailer
    from karu.mail.message import Address
    from karu.mail.transports import (
        DiscardTransport,
        LogTransport,
        MemoryTransport,
        SmtpTransport,
    )

    cfg = app.config.mail
    transports: dict[str, Any] = {}

    if "log" not in app._mailers:
        local = app.config.app.env.strip().lower() == "local"
        transports["log"] = LogTransport(logger=app.logger, show_body=local)
    if "discard" not in app._mailers:
        transports["discard"] = DiscardTransport()
    if "memory" not in app._mailers:
        transports["memory"] = MemoryTransport()
    if "smtp" not in app._mailers:
        transports["smtp"] = SmtpTransport(
            cfg.host,
            cfg.port,
            username=cfg.username or None,
            password=cfg.password,
            use_tls=cfg.use_tls,
            start_tls=cfg.start_tls,
        )
    transports.update(app._mailers)

    default_mailer = _resolve_backend_name(str(cfg.mailer), set(app._mailers), _BUILTIN_MAILERS)
    fallback_name = app.brand.name if cfg.from_name is None else cfg.from_name

    async def _runtime_from() -> Address:
        email = str(await app.settings.get("mail.from_address"))
        name = str(await app.settings.get("mail.from_name"))
        return Address(email=email, name=name if name else fallback_name)

    return Mailer(
        transports,
        default=default_mailer,
        default_from=Address(email=cfg.from_address, name=fallback_name),
        from_resolver=_runtime_from,
        views=app.views,
        queue_resolver=lambda: app.queue,
    )


def build_notifications(app: Any) -> Any:
    """Create the per-App NotificationManager lazily with built-in and custom channels."""
    from karu.notification.manager import NotificationManager

    return NotificationManager(
        app,
        channels=app._notification_channels,
        queue_resolver=lambda: app.queue,
    )


def build_search_engine(app: Any) -> Any:
    """Resolve the SearchEngine from Options.search_engine or SearchConfig."""
    opt = app.options.search_engine
    if opt is not None:
        return resolve_option_or_factory(opt, app)
    from karu.search.engines import (
        DatabaseSearchEngine,
        MemorySearchEngine,
        NullSearchEngine,
        PgVectorSearchEngine,
    )

    cfg = app.config.search
    driver = cfg.driver
    if driver == "memory":
        return MemorySearchEngine()
    if driver == "database":
        return DatabaseSearchEngine(app)
    if driver == "pgvector":
        return PgVectorSearchEngine(app)
    return NullSearchEngine()


def build_search(app: Any) -> Any:
    """Create the per-App SearchManager lazily from Options, SearchConfig, and models."""
    from karu.search.manager import SearchManager

    return SearchManager(
        engine=build_search_engine(app),
        models=app._searchable_models,
    )


def build_feature_manager(app: Any) -> Any:
    """Create the per-App FeatureManager lazily from Options or FeaturesConfig."""
    from karu.feature.manager import FeatureManager
    from karu.feature.store import DatabaseFeatureStore, MemoryFeatureStore

    opt = app.options.feature_store
    if opt is not None:
        store = resolve_option_or_factory(opt, app)
    elif app.config.features.store == "database":
        store = DatabaseFeatureStore(app, clock=AppClockProxy(app))
    else:
        store = MemoryFeatureStore()
    return FeatureManager(store=store, definitions=app._feature_defs)


def build_settings_manager(app: Any) -> Any:
    """Create the per-App SettingsManager lazily from Options or SettingsConfig."""
    from karu.settings.manager import SettingsManager
    from karu.settings.store import DatabaseSettingsStore, MemorySettingsStore

    clock = AppClockProxy(app)
    opt = app.options.settings_store
    if opt is not None:
        store = resolve_option_or_factory(opt, app)
    elif app.config.settings.store == "database":
        store = DatabaseSettingsStore(app, clock=clock)
    else:
        store = MemorySettingsStore()
    return SettingsManager(store=store, definitions=app._setting_defs, clock=clock)


async def shutdown_services(app: Any) -> None:
    """Close ``app.ai`` and the ``app.http`` client the app built, and reset the managers."""
    app._mail = None
    app._notifications = None
    app._search = None
    push, app._push = getattr(app, "_push", None), None
    if push is not None:
        try:
            await push.close()
        except Exception:
            _logger.exception("Error closing app.push during shutdown.")
    ai_manager = getattr(app, "_ai", None)
    if ai_manager is not None:
        app._ai = None
        try:
            await ai_manager.close()
        except Exception:
            _logger.exception("Error closing app.ai during shutdown.")
    http_client, app._http = getattr(app, "_http", None), None
    if http_client is not None and http_client is not app.options.http_client:
        close_fn = getattr(http_client, "close", None)
        if callable(close_fn):
            try:
                await close_fn()
            except Exception:
                _logger.exception("Error closing app.http during shutdown.")
    app._features = app._settings = app._audit = app._storage = None


class ServicesAppMixin:
    """Lazy ``app.storage``, ``app.http``, ``app.mail`` and the other services of this module."""

    options: Any
    _storage: Any
    _http: Any
    _mail: Any
    _notifications: Any
    _push: Any
    _search: Any
    _ai: Any
    _features: Any
    _settings: Any
    _audit: Any

    @property
    def storage(self) -> StorageManager:
        if self._storage is None:
            self._storage = build_storage(self)
        return self._storage

    @property
    def http(self) -> Client:
        if self._http is None:
            given = self.options.http_client
            if given is None:
                from karu.httpclient.client import Client

                given = Client()
            self._http = given
        return self._http

    @property
    def mail(self) -> Mailer:
        if self._mail is None:
            self._mail = build_mail(self)
        return self._mail

    @property
    def notifications(self) -> NotificationManager:
        if self._notifications is None:
            self._notifications = build_notifications(self)
        return self._notifications

    def swap_notifications(self, manager: NotificationManager) -> NotificationManager:
        """Replace this App's NotificationManager and return the previous one."""
        previous = self.notifications
        self._notifications = manager
        return previous

    @property
    def push(self) -> PushManager:
        """The devices that take push notifications. ``PWA(push=...)`` turns them on."""
        if self._push is None:
            from karu.notification.push.manager import PushManager

            self._push = PushManager(self)
        return self._push

    @property
    def search(self) -> SearchManager:
        if self._search is None:
            self._search = build_search(self)
        return self._search

    def swap_search(self, manager: SearchManager) -> SearchManager:
        """Replace this App's SearchManager and return the previous one."""
        previous = self.search
        self._search = manager
        return previous

    @property
    def ai(self) -> AIManager:
        if self._ai is None:
            from karu.ai.manager import AIManager

            self._ai = AIManager(self)
        return self._ai

    def swap_ai(self, manager: AIManager) -> AIManager:
        """Replace this App's AIManager and return the previous one."""
        previous = self.ai
        self._ai = manager
        return previous

    @property
    def features(self) -> FeatureManager:
        if self._features is None:
            self._features = build_feature_manager(self)
        return self._features

    def swap_features(self, manager: FeatureManager) -> FeatureManager:
        """Replace this App's FeatureManager and return the previous one."""
        previous = self.features
        self._features = manager
        return previous

    @property
    def settings(self) -> SettingsManager:
        if self._settings is None:
            self._settings = build_settings_manager(self)
        return self._settings

    def swap_settings(self, manager: SettingsManager) -> SettingsManager:
        """Replace this App's SettingsManager and return the previous one."""
        previous = self.settings
        self._settings = manager
        return previous
