"""Core services: logger, encrypter, redis, hasher, rate limiter, social login, and shutdown."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from karu._boot_cache import build_cache
from karu._boot_cache import validate_cache_config as _validate_cache_config
from karu._boot_reporter import AppErrorReporter
from karu.config._paths import db_url_problem

_logger = logging.getLogger("karu.runtime")

__all__ = [
    "AppClockProxy",
    "AppErrorReporter",
    "build_cache",
    "build_hasher",
    "build_rate_limiter",
    "build_redis",
    "build_social",
    "init_core_services",
    "init_core_state",
    "shutdown_runtime",
]


def _validate_db_urls(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.db is not None:
        return
    urls = {"DB_URL": (cfg.database.url,), "DB_READ_URLS": cfg.database.read_urls}
    for name, values in urls.items():
        for value in values:
            if problem := db_url_problem(value.get_secret_value()):
                errors.append(ValueError(f"Unsupported {name} {problem}"))


def init_core_services(
    opts: Any, cfg: Any, env: Any, registrar: Any, errors: list[Exception]
) -> tuple[Any, Any, Any]:
    """Initialize logger, optional Encrypter, and trusted Proxies collecting boot errors."""
    from karu._boot import normalize_log_handlers
    from karu._boot_lifecycle import log_app_warning
    from karu.config.env import TESTING_DEFAULT_APP_KEY, is_production_env
    from karu.crypt.encrypter import Encrypter
    from karu.crypt.types import CryptError
    from karu.log.logger import create_logger, wrap
    from karu.web.proxy import parse_proxies

    log_handlers = (*registrar.log_handlers, *normalize_log_handlers(opts.log_handler))
    if opts.logger is not None:
        app_logger = opts.logger
        for handler in log_handlers:
            app_logger = wrap(app_logger, handler)
    else:
        app_logger = None
        try:
            app_logger = create_logger(
                cfg.log,
                env=cfg.app.env,
                handlers=log_handlers,
                root=env.root,
                extra_processors=opts.log_extra_processors,
                extra_secret_keys=opts.log_secret_keys,
            )
        except OSError as exc:  # the log file can't be written
            errors.append(exc)
    if is_production_env(cfg.app.env):
        if cfg.app.key.get_secret_value().strip() == TESTING_DEFAULT_APP_KEY or any(
            k.get_secret_value().strip() == TESTING_DEFAULT_APP_KEY for k in cfg.app.previous_keys
        ):
            errors.append(
                ValueError(
                    "Refusing to boot in production with the default testing APP_KEY; "
                    "generate a unique key with 'karu key:generate'."
                )
            )
        if cfg.app.debug:
            log_app_warning(
                app_logger,
                "app.debug_in_production",
                (
                    "APP_DEBUG=true is enabled in production; disable debug mode "
                    "to avoid exposing tracebacks."
                ),
            )
    encrypter: Any = None
    if cfg.app.key.get_secret_value().strip():
        try:
            encrypter = Encrypter(cfg.app.key, cfg.app.previous_keys)
        except (ValueError, CryptError) as exc:
            errors.append(exc)
    proxies: Any = None
    try:
        proxies = parse_proxies(*cfg.server.trusted_proxies)
    except ValueError as exc:
        errors.append(exc)
    _validate_cache_config(opts, cfg, errors)
    _validate_db_urls(opts, cfg, errors)
    return app_logger, encrypter, proxies


class AppClockProxy:
    """Delegates clock lookups to the owning App so TestClient travel/freeze applies."""

    __slots__ = ("_app",)

    def __init__(self, app: Any) -> None:
        self._app = app

    def now(self) -> Any:
        return self._app.clock.now()


def build_redis(app: Any) -> Any:
    """Create the per-App Connections registry from REDIS_URL, CACHE_URL and options.redis_urls."""
    from karu._internal.redis_config import configured_urls
    from karu.redis.connections import Connections

    return Connections(
        configured_urls(app.options, app.config),
        max_connections=app.config.redis.max_connections,
        pool_timeout=app.config.redis.pool_timeout,
    )


def build_hasher(app: Any) -> Any:
    """Create the per-App bounded async password Hasher."""
    from karu.hash.hasher import Hasher

    return Hasher(app.config.hashing)


def build_rate_limiter(app: Any) -> Any:
    """Create the per-App RateLimiter backed by the default cache store."""
    from karu.rate.limiter import RateLimiter

    limiter = RateLimiter(app.cache.use(), clock=AppClockProxy(app))
    for name, fn in app._rate_limiter_rules.items():
        limiter.for_(name, fn)
    return limiter


def build_social(app: Any) -> Any:
    """Create the per-App SocialManager populated from options.social_providers."""
    from karu.auth.social.providers import SocialManager

    opt = app.options.social_providers
    providers = opt(app.config) if callable(opt) else opt
    return SocialManager(providers or None)


def init_core_state(app: Any, registrar: Any) -> None:
    """Attach the packages' rate limits and hooks onto App."""
    app._rate_limiter_rules = dict(registrar.rate_limiter_items)
    app._startup_hooks = tuple(registrar.startup_hooks)
    app._shutdown_hooks = tuple(registrar.shutdown_hooks)


async def shutdown_runtime(app: Any) -> None:
    """Close hooks and lazy resources: hooks -> ticks -> http -> cache -> redis -> hasher -> db."""
    from karu._boot_queue import shutdown_queue
    from karu._boot_services import shutdown_services

    errors: list[tuple[str, Exception]] = []
    hooks, app._hooks_to_stop = app._hooks_to_stop, ()  # taken once: a second close runs none
    if hooks:
        async with app.scope():
            for hook in reversed(hooks):
                try:
                    outcome = hook.fn()
                    if inspect.isawaitable(outcome):
                        await outcome
                except Exception as exc:
                    _logger.exception("Error executing shutdown hook.")
                    errors.append(("shutdown_hook", exc))
    await shutdown_queue(app)
    await shutdown_services(app)
    for attr in (
        "_features",
        "_storage",
        "_rate_limiter",
        "_social",
        "_views",
        "_vite",
        "_inertia",
        "_session_guard",  # it holds the hasher that is closed below
    ):
        setattr(app, attr, None)
    targets: list[tuple[str, Any, bool]] = [
        ("cache", app._cache, True),
        ("redis", app._redis, True),
        ("hasher", app._hasher, False),
    ]
    for name, _, _ in targets:
        setattr(app, f"_{name}", None)
    if getattr(app, "_owns_db", False) and getattr(app, "_db", None) is not None:
        targets.append(("db", app._db, True))
        app._db, app._owns_db = None, False
    for name, resource, is_async in targets:
        if resource is None:
            continue
        try:
            if is_async:
                await resource.close()
            else:
                resource.close()
        except Exception as exc:
            _logger.exception("Error closing %s during shutdown.", name)
            errors.append((name, exc))
    if errors:
        _logger.warning("Runtime shutdown encountered %d error(s).", len(errors))


def attach_morphs(db: Any, morphs: Any) -> Any:
    """Give ``db`` the app's morph map so ``db=`` calls resolve aliases without a UnitScope."""
    if getattr(db, "morphs", None) is None:
        db.morphs = morphs
    return db
