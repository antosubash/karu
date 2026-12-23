"""Lazy Phase 6 runtime builders, shutdown hook, and App mixin
(storage, http, mail, sms, slack, notifications)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from karu._internal.fs import resolve_app_dir

if TYPE_CHECKING:
    from karu.httpclient.client import Client
    from karu.mail.manager import Mailer
    from karu.notification.manager import NotificationManager
    from karu.search.manager import SearchManager
    from karu.slack.manager import SlackManager
    from karu.sms.manager import SmsManager
    from karu.storage.manager import StorageManager

_logger = logging.getLogger("karu.runtime")
_BUILTIN_SESSION_DRIVERS = frozenset({"cookie", "database", "memory", "file", "redis"})
_BUILTIN_MAILERS = frozenset({"log", "discard", "memory", "smtp", "resend", "ses"})
_BUILTIN_FILESYSTEM_DISKS = frozenset({"local", "public", "memory", "s3"})

__all__ = [
    "Phase6AppMixin",
    "build_http_client",
    "build_mail",
    "build_notifications",
    "build_search",
    "build_slack",
    "build_sms",
    "build_storage",
    "ensure_phase6_jobs_registered",
    "init_phase6_state",
    "shutdown_phase6",
    "validate_phase6_config",
]


def _resolve_backend_name(raw: str, custom: set[str], builtins: frozenset[str]) -> str:
    name = raw.strip()
    return name if name in custom or name.lower() not in builtins else name.lower()


def validate_phase6_config(opts: Any, cfg: Any, registrar: Any, errors: list[Exception]) -> None:
    """Validate SESSION_DRIVER, MAIL_MAILER, and FILESYSTEM_DISK loudly at boot."""
    if opts.session_store is None:
        session_driver = str(cfg.session.driver).strip().lower()
        if session_driver not in _BUILTIN_SESSION_DRIVERS:
            errors.append(ValueError(f"Unsupported SESSION_DRIVER: {session_driver!r}."))
        elif session_driver == "redis":
            has_redis_url = bool(cfg.redis.url.get_secret_value().strip())
            redis_urls = opts.redis_urls or {}
            if not (has_redis_url or "session" in redis_urls or "default" in redis_urls):
                errors.append(
                    ValueError(
                        "SESSION_DRIVER is 'redis' but no Redis connection is configured "
                        "(set REDIS_URL or pass options.redis_urls)."
                    )
                )

    custom_mailers = set(registrar.mailer_items) | set(opts.mailers or ())
    mailer = _resolve_backend_name(str(cfg.mail.mailer), custom_mailers, _BUILTIN_MAILERS)
    if mailer not in _BUILTIN_MAILERS and mailer not in custom_mailers:
        errors.append(ValueError(f"Unsupported MAIL_MAILER: {mailer!r}."))
    elif (
        mailer == "resend"
        and "resend" not in custom_mailers
        and not cfg.mail.resend_api_key.get_secret_value().strip()
    ):
        errors.append(ValueError("MAIL_MAILER is 'resend' but RESEND_API_KEY is not configured."))
    elif mailer == "ses" and "ses" not in custom_mailers:
        if (
            not cfg.mail.ses_access_key_id.strip()
            or not cfg.mail.ses_secret_access_key.get_secret_value().strip()
        ):
            errors.append(
                ValueError(
                    "MAIL_MAILER is 'ses' but AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY "
                    "are not configured."
                )
            )
        from karu.mail.ses import _resolve_ses_endpoint

        try:
            _resolve_ses_endpoint(
                cfg.mail.ses_region,
                cfg.mail.ses_endpoint_url.strip() or None,
                allow_http=cfg.mail.ses_allow_http,
            )
        except ValueError as exc:
            errors.append(exc)

    custom_disks = set(registrar.disk_items) | set(opts.disks or ())
    disk = _resolve_backend_name(
        str(cfg.filesystems.default), custom_disks, _BUILTIN_FILESYSTEM_DISKS
    )
    if disk not in _BUILTIN_FILESYSTEM_DISKS and disk not in custom_disks:
        errors.append(ValueError(f"Unsupported FILESYSTEM_DISK: {disk!r}."))
    elif disk == "s3" and "s3" not in custom_disks and not cfg.filesystems.s3_bucket.strip():
        errors.append(ValueError("FILESYSTEM_DISK is 's3' but S3_BUCKET is not configured."))

    from karu._boot_v020 import validate_v020_config

    validate_v020_config(opts, cfg, registrar, errors)


def init_phase6_state(app: Any, registrar: Any) -> None:
    """Attach lazy Phase 6 runtime state onto App without importing optional extras."""
    disks: dict[str, Any] = dict(registrar.disk_items)
    if app.options.disks:
        disks.update(app.options.disks)
    mailers: dict[str, Any] = dict(registrar.mailer_items)
    if app.options.mailers:
        mailers.update(app.options.mailers)
    notif_channels: dict[str, Any] = dict(registrar.notification_channel_items)
    if app.options.notification_channels:
        notif_channels.update(app.options.notification_channels)
    searchable_models: list[type[Any]] = list(registrar.searchable_items)
    if app.options.searchable_models:
        searchable_models.extend(app.options.searchable_models)
    app._disks = disks
    app._mailers = mailers
    app._sms_driver = registrar.sms_driver_item
    app._slack_driver = registrar.slack_driver_item
    app._notification_channels = notif_channels
    app._searchable_models = tuple(searchable_models)
    app._storage = None
    app._mail = None
    app._sms = None
    app._slack = None
    app._notifications = None
    app._search = None
    app._http = app.options.http_client
    if app._searchable_models:
        from karu.search.sync import wire_searchable_models

        wire_searchable_models(app)


def ensure_phase6_jobs_registered(registry: Any) -> None:
    """Register allowlisted JSON mail, notification, and search sync jobs once."""
    from karu.mail.manager import SendMailJob
    from karu.notification.manager import SendNotificationJob
    from karu.search.sync import SearchSyncJob

    if not registry.is_registered(SendMailJob.__karu_job_name__):
        registry.register(SendMailJob)
    if not registry.is_registered(SendNotificationJob.__karu_job_name__):
        registry.register(SendNotificationJob)
    if not registry.is_registered(SearchSyncJob.__karu_job_name__):
        registry.register(SearchSyncJob)


def build_storage(app: Any) -> Any:
    """Create the per-App StorageManager lazily from FilesystemsConfig and overrides."""
    from karu._boot_runtime import AppClockProxy
    from karu.storage.local import LocalDisk
    from karu.storage.manager import StorageManager
    from karu.storage.memory import MemoryDisk
    from karu.storage.s3 import S3Config, S3Disk

    cfg = app.config.filesystems
    clock_proxy = AppClockProxy(app)
    disks: dict[str, Any] = {}

    if "local" not in app._disks:
        disks["local"] = LocalDisk(
            resolve_app_dir(app, cfg.local_root),
            public=False,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if "public" not in app._disks:
        disks["public"] = LocalDisk(
            resolve_app_dir(app, cfg.public_root),
            public=True,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if "memory" not in app._disks:
        disks["memory"] = MemoryDisk(
            public=False,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if cfg.s3_bucket.strip() and "s3" not in app._disks:
        disks["s3"] = S3Disk(
            S3Config(
                bucket=cfg.s3_bucket.strip(),
                endpoint=cfg.s3_endpoint.strip() or None,
                region=cfg.s3_region.strip() or "us-east-1",
                access_key_id=cfg.s3_access_key.strip(),
                secret_access_key=cfg.s3_secret_key,
                allow_http=cfg.s3_allow_http,
                force_path_style=cfg.s3_force_path_style,
                connect_timeout=cfg.s3_connect_timeout,
                timeout=cfg.s3_timeout,
            ),
            clock=clock_proxy,
        )
    disks.update(app._disks)
    default_disk = _resolve_backend_name(
        str(cfg.default), set(app._disks), _BUILTIN_FILESYSTEM_DISKS
    )
    return StorageManager(default=default_disk, disks=disks)


def build_http_client(app: Any) -> Any:
    """Create the per-App outbound HTTP Client lazily."""
    from karu.httpclient.client import Client

    _ = app
    return Client()


def build_mail(app: Any) -> Any:
    """Create the per-App Mailer lazily from MailConfig and registered overrides."""
    from karu.mail.manager import Mailer
    from karu.mail.message import Address
    from karu.mail.transports import (
        DiscardTransport,
        LogTransport,
        MemoryTransport,
        ResendTransport,
        SESTransport,
        SmtpTransport,
    )

    cfg = app.config.mail
    transports: dict[str, Any] = {}

    if "log" not in app._mailers:
        transports["log"] = LogTransport(logger=app.logger)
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
    if cfg.resend_api_key.get_secret_value().strip() and "resend" not in app._mailers:
        transports["resend"] = ResendTransport(cfg.resend_api_key)
    if (
        cfg.ses_access_key_id.strip()
        and cfg.ses_secret_access_key.get_secret_value().strip()
        and "ses" not in app._mailers
    ):
        transports["ses"] = SESTransport(
            region=cfg.ses_region,
            access_key_id=cfg.ses_access_key_id,
            secret_access_key=cfg.ses_secret_access_key,
            session_token=cfg.ses_session_token.get_secret_value().strip() or None,
            endpoint_url=cfg.ses_endpoint_url.strip() or None,
            allow_http_for_testing=cfg.ses_allow_http,
        )
    transports.update(app._mailers)

    ensure_phase6_jobs_registered(app.queue.registry)
    default_mailer = _resolve_backend_name(str(cfg.mailer), set(app._mailers), _BUILTIN_MAILERS)
    return Mailer(
        transports,
        default=default_mailer,
        default_from=Address(email=cfg.from_address, name=cfg.from_name),
        views=app.views,
        queue_resolver=lambda: app.queue,
    )


def build_sms(app: Any) -> Any:
    """Create the per-App SmsManager lazily from Options, Registrar, or SMSConfig."""
    from karu._boot_v020 import build_sms_driver
    from karu.sms.manager import SmsManager

    return SmsManager(
        driver=build_sms_driver(app),
        default_from=app.config.sms.from_number.strip() or None,
        logger=app.logger,
    )


def build_slack(app: Any) -> Any:
    """Create the per-App SlackManager lazily from Options, Registrar, or SlackConfig."""
    from karu._boot_v020 import build_slack_driver
    from karu.slack.manager import SlackManager

    return SlackManager(
        driver=build_slack_driver(app),
        default_channel=app.config.slack.default_channel.strip() or None,
        logger=app.logger,
    )


def build_notifications(app: Any) -> Any:
    """Create the per-App NotificationManager lazily with built-in and custom channels."""
    from karu.notification.manager import NotificationManager

    ensure_phase6_jobs_registered(app.queue.registry)
    return NotificationManager(
        app,
        channels=app._notification_channels,
        queue_resolver=lambda: app.queue,
    )


def build_search(app: Any) -> Any:
    """Create the per-App SearchManager lazily from Options, SearchConfig, and models."""
    from karu._boot_v020 import build_search_engine
    from karu.search.manager import SearchManager

    return SearchManager(
        engine=build_search_engine(app),
        models=app._searchable_models,
    )


async def shutdown_phase6(app: Any) -> None:
    """Close lazy Phase 6 resources (app.http) and reset Phase 6 managers on shutdown."""
    app._mail = None
    app._sms = None
    app._slack = None
    app._notifications = None
    app._search = None
    http_client = getattr(app, "_http", None)
    if http_client is not None:
        app._http = None
        close_fn = getattr(http_client, "close", None)
        if callable(close_fn):
            try:
                await close_fn()
            except Exception:
                _logger.exception("Error closing app.http during shutdown.")


class Phase6AppMixin:
    """Lazy Phase 6 runtime properties mixed into App (storage, http, mail, sms, slack, notif)."""

    _storage: Any
    _http: Any
    _mail: Any
    _sms: Any
    _slack: Any
    _notifications: Any
    _search: Any
    _queue: Any

    @property
    def storage(self) -> StorageManager:
        if self._storage is None:
            self._storage = build_storage(self)
        return self._storage

    @property
    def http(self) -> Client:
        if self._http is None:
            self._http = build_http_client(self)
        return self._http

    @property
    def mail(self) -> Mailer:
        if self._mail is None:
            self._mail = build_mail(self)
        return self._mail

    @property
    def sms(self) -> SmsManager:
        if self._sms is None:
            self._sms = build_sms(self)
        return self._sms

    def swap_sms(self, manager: SmsManager) -> SmsManager:
        """Replace this App's SmsManager and return the previous one."""
        previous = self.sms
        self._sms = manager
        return previous

    @property
    def slack(self) -> SlackManager:
        if self._slack is None:
            self._slack = build_slack(self)
        return self._slack

    def swap_slack(self, manager: SlackManager) -> SlackManager:
        """Replace this App's SlackManager and return the previous one."""
        previous = self.slack
        self._slack = manager
        return previous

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
    def queue(self) -> Any:
        if self._queue is None:
            from karu._boot_phase5 import build_queue_manager

            self._queue = build_queue_manager(self)
        ensure_phase6_jobs_registered(self._queue.registry)
        return self._queue
