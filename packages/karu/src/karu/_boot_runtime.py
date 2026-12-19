"""Lazy Phase 3 runtime builders and shutdown hooks owned by App."""

from __future__ import annotations

import contextlib
import logging
from typing import Any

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
    "shutdown_runtime",
]


def _validate_cache_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.cache_stores:
        return
    driver = str(cfg.cache.driver).strip().lower()
    if driver == "memory":
        return
    if driver == "redis":
        has_cache_url = bool(cfg.cache.url.get_secret_value().strip())
        has_redis_url = bool(cfg.redis.url.get_secret_value().strip())
        redis_urls = opts.redis_urls or {}
        has_named = "cache" in redis_urls or "default" in redis_urls
        if not (has_cache_url or has_redis_url or has_named):
            errors.append(
                ValueError(
                    "CACHE_DRIVER is 'redis' but no Redis connection is configured "
                    "(set CACHE_URL or REDIS_URL, or pass options.redis_urls)."
                )
            )
        return
    errors.append(ValueError(f"Unsupported CACHE_DRIVER: {driver!r}."))


def init_core_services(
    opts: Any, cfg: Any, env: Any, registrar: Any, errors: list[Exception]
) -> tuple[Any, Any, Any]:
    """Initialize logger, optional Encrypter, and trusted Proxies collecting boot errors."""
    from karu._boot import normalize_log_handlers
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
        app_logger = create_logger(cfg.log, env=cfg.app.env, handlers=log_handlers, root=env.root)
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
    return app_logger, encrypter, proxies


class AppClockProxy:
    """Delegates clock lookups to the owning App so TestClient travel/freeze applies."""

    __slots__ = ("_app",)

    def __init__(self, app: Any) -> None:
        self._app = app

    def now(self) -> Any:
        return self._app.clock.now()


class AppErrorReporter:
    """Default ErrorReporterProtocol implementation logging to the App's own logger."""

    __slots__ = ("_app",)

    def __init__(self, app: Any) -> None:
        self._app = app

    async def report(self, exc: BaseException, **context: Any) -> None:
        app_logger = self._app.logger
        if app_logger is None:
            return
        with contextlib.suppress(Exception):
            app_logger.error("app.error", error_type=type(exc).__name__, error=str(exc), **context)


def build_redis(app: Any) -> Any:
    """Create the per-App Connections registry from REDIS_URL and options.redis_urls."""
    from karu.redis.connections import Connections

    default_url = app.config.redis.url.get_secret_value().strip() or None
    return Connections(app.options.redis_urls or None, default_url=default_url)


def build_cache(app: Any) -> Any:
    """Create the per-App CacheManager honoring options.cache_stores and CACHE_DRIVER."""
    from karu.cache.manager import CacheManager
    from karu.cache.stores_local import MemoryStore

    stores = dict(app.options.cache_stores) if app.options.cache_stores else None
    if stores is None:
        driver = str(app.config.cache.driver).strip().lower()
        if driver == "redis":
            from karu.redis.stores import RedisCacheStore

            url = app.config.cache.url.get_secret_value().strip()
            if url and "cache" not in app.redis.names():
                app.redis.add("cache", url)
            conn_name = "cache" if "cache" in app.redis.names() else "default"
            if conn_name not in app.redis.names():
                raise ValueError(
                    "CACHE_DRIVER is 'redis' but no Redis connection is configured "
                    "(set CACHE_URL or REDIS_URL, or pass options.redis_urls)."
                )
            prefix = app.config.cache.prefix.rstrip(":") + ":"
            stores = {"default": RedisCacheStore(app.redis.from_(conn_name), prefix=prefix)}
        elif driver == "memory":
            stores = {"default": MemoryStore(clock=app.clock)}
        else:
            raise ValueError(f"Unsupported CACHE_DRIVER: {driver!r}.")
    return CacheManager(stores, clock=app.clock)


def build_hasher(app: Any) -> Any:
    """Create the per-App bounded async password Hasher."""
    from karu.hash.hasher import Hasher

    return Hasher(app.config.hashing)


def build_rate_limiter(app: Any) -> Any:
    """Create the per-App RateLimiter backed by the default cache store."""
    from karu.rate.limiter import RateLimiter

    return RateLimiter(app.cache.use(), clock=app.clock)


def build_social(app: Any) -> Any:
    """Create the per-App SocialManager populated from options.social_providers."""
    from karu.auth.social.providers import SocialManager

    return SocialManager(app.options.social_providers or None)


async def shutdown_runtime(app: Any) -> None:
    """Close lazy Phase 3 resources owned by App safely: cache -> redis -> hasher -> db."""
    errors: list[tuple[str, Exception]] = []
    if app._cache is not None:
        cache, app._cache = app._cache, None
        try:
            await cache.close()
        except Exception as exc:
            _logger.exception("Error closing cache during shutdown.")
            errors.append(("cache", exc))
    if app._redis is not None:
        redis, app._redis = app._redis, None
        try:
            await redis.close()
        except Exception as exc:
            _logger.exception("Error closing redis during shutdown.")
            errors.append(("redis", exc))
    if app._hasher is not None:
        hasher, app._hasher = app._hasher, None
        try:
            hasher.close()
        except Exception as exc:
            _logger.exception("Error closing hasher during shutdown.")
            errors.append(("hasher", exc))
    if getattr(app, "_owns_db", False) and getattr(app, "_db", None) is not None:
        db, app._db, app._owns_db = app._db, None, False
        try:
            await db.close()
        except Exception as exc:
            _logger.exception("Error closing database during shutdown.")
            errors.append(("db", exc))
    if errors:
        _logger.warning("Runtime shutdown encountered %d error(s).", len(errors))
