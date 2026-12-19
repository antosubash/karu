"""Lazy Phase 6 runtime builders, shutdown hook, and App mixin (storage, http, mail)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

_logger = logging.getLogger("karu.runtime")

__all__ = [
    "Phase6AppMixin",
    "build_http_client",
    "build_mail",
    "build_storage",
    "ensure_mail_job_registered",
    "init_phase6_state",
    "shutdown_phase6",
]


def _resolve_app_dir(app: Any, raw_path: str) -> Path:
    path = Path(raw_path)
    root = getattr(getattr(app, "env", None), "root", None)
    return Path(root) / path if not path.is_absolute() and root is not None else path


def init_phase6_state(app: Any, registrar: Any) -> None:
    """Attach lazy Phase 6 runtime state onto App without importing optional extras."""
    disks: dict[str, Any] = dict(registrar.disk_items)
    if app.options.disks:
        disks.update(app.options.disks)
    mailers: dict[str, Any] = dict(registrar.mailer_items)
    if app.options.mailers:
        mailers.update(app.options.mailers)
    app._disks = disks
    app._mailers = mailers
    app._storage = None
    app._mail = None
    app._http = app.options.http_client


def ensure_mail_job_registered(registry: Any) -> None:
    """Register the allowlisted JSON SendMailJob on a QueueManager registry once."""
    from karu.mail.manager import SendMailJob

    if not registry.is_registered(SendMailJob.__karu_job_name__):
        registry.register(SendMailJob)


def build_storage(app: Any) -> Any:
    """Create the per-App StorageManager lazily from FilesystemsConfig and overrides."""
    from karu._boot_runtime import AppClockProxy
    from karu.storage.local import LocalDisk
    from karu.storage.manager import StorageManager
    from karu.storage.s3 import S3Config, S3Disk

    cfg = app.config.filesystems
    clock_proxy = AppClockProxy(app)
    disks: dict[str, Any] = {}

    if "local" not in app._disks:
        disks["local"] = LocalDisk(
            _resolve_app_dir(app, cfg.local_root),
            public=False,
            encrypter=app.encrypter,
            clock=clock_proxy,
        )
    if "public" not in app._disks:
        disks["public"] = LocalDisk(
            _resolve_app_dir(app, cfg.public_root),
            public=True,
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
                connect_timeout=cfg.s3_connect_timeout,
                timeout=cfg.s3_timeout,
            ),
            clock=clock_proxy,
        )
    disks.update(app._disks)
    return StorageManager(default=cfg.default, disks=disks)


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
        ResendTransport,
        SmtpTransport,
    )

    cfg = app.config.mail
    transports: dict[str, Any] = {}

    if "log" not in app._mailers:
        transports["log"] = LogTransport(logger=app.logger)
    if "discard" not in app._mailers:
        transports["discard"] = DiscardTransport()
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
    transports.update(app._mailers)

    ensure_mail_job_registered(app.queue.registry)
    return Mailer(
        transports,
        default=cfg.mailer,
        default_from=Address(email=cfg.from_address, name=cfg.from_name),
        views=app.views,
        queue_resolver=lambda: app.queue,
    )


async def shutdown_phase6(app: Any) -> None:
    """Close lazy Phase 6 resources (app.http) and reset mail cleanly on shutdown."""
    app._mail = None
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
    """Lazy Phase 6 runtime properties mixed into App (storage, http, mail)."""

    _storage: Any
    _http: Any
    _mail: Any
    _queue: Any

    @property
    def storage(self) -> Any:
        if self._storage is None:
            self._storage = build_storage(self)
        return self._storage

    @property
    def http(self) -> Any:
        if self._http is None:
            self._http = build_http_client(self)
        return self._http

    @property
    def mail(self) -> Any:
        if self._mail is None:
            self._mail = build_mail(self)
        return self._mail

    @property
    def queue(self) -> Any:
        if self._queue is None:
            from karu._boot_phase5 import build_queue_manager

            self._queue = build_queue_manager(self)
        ensure_mail_job_registered(self._queue.registry)
        return self._queue
