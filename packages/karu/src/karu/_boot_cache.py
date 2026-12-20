"""Cache configuration validation and lazy CacheManager builder for App."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from karu._internal.fs import resolve_app_dir

_logger = logging.getLogger("karu.runtime")

__all__ = ["build_cache", "validate_cache_config"]


def _resolve_cache_dir(app: Any) -> Path:
    env = getattr(app, "env", None)
    raw_dir = env.string("CACHE_PATH", "").strip() if env is not None else ""
    return resolve_app_dir(app, raw_dir or "storage/cache", fallback_cwd=True)


def validate_cache_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    """Validate CACHE_DRIVER against supported drivers when cache_stores is unset."""
    if opts.cache_stores:
        return
    driver = str(cfg.cache.driver).strip().lower()
    if driver in ("memory", "database", "file", "failover", "discard"):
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


def _build_redis_cache_store(app: Any) -> Any:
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
    return RedisCacheStore(app.redis.from_(conn_name), prefix=prefix)


def build_cache(app: Any) -> Any:
    """Create the per-App CacheManager honoring options.cache_stores and CACHE_DRIVER."""
    from karu._boot_runtime import AppClockProxy
    from karu.cache.manager import CacheManager
    from karu.cache.stores_local import MemoryStore

    clock_proxy = AppClockProxy(app)
    stores = dict(app.options.cache_stores) if app.options.cache_stores else None
    if stores is None:
        driver = str(app.config.cache.driver).strip().lower()
        if driver == "redis":
            stores = {"default": _build_redis_cache_store(app)}
        elif driver == "database":
            from karu.cache.database import DatabaseStore

            stores = {"default": DatabaseStore(app.db, clock=clock_proxy)}
        elif driver == "file":
            from karu.cache.file_store import FileStore

            stores = {"default": FileStore(_resolve_cache_dir(app), clock=clock_proxy)}
        elif driver == "failover":
            from karu.cache.file_store import FileStore
            from karu.cache.stores_extra import FailoverStore

            cache_dir = _resolve_cache_dir(app)
            has_redis = (
                bool(app.config.cache.url.get_secret_value().strip())
                or bool(app.config.redis.url.get_secret_value().strip())
                or "cache" in app.redis.names()
                or "default" in app.redis.names()
            )
            if has_redis:
                primary: Any = _build_redis_cache_store(app)
                try:
                    secondary: Any = FileStore(cache_dir, clock=clock_proxy)
                except OSError as exc:
                    _logger.warning(
                        "Failover cache fallback init failed at %s; using memory store: %s",
                        cache_dir,
                        exc,
                    )
                    secondary = MemoryStore(clock=clock_proxy)
                stores = {"default": FailoverStore(primary, secondary)}
            else:
                secondary = MemoryStore(clock=clock_proxy)
                try:
                    primary = FileStore(cache_dir, clock=clock_proxy)
                except OSError as exc:
                    _logger.warning(
                        "Failover cache primary init failed at %s; using memory store: %s",
                        cache_dir,
                        exc,
                    )
                    stores = {"default": secondary}
                else:
                    stores = {"default": FailoverStore(primary, secondary)}
        elif driver == "discard":
            from karu.cache.stores_extra import DiscardStore

            stores = {"default": DiscardStore()}
        elif driver == "memory":
            stores = {"default": MemoryStore(clock=clock_proxy)}
        else:
            raise ValueError(f"Unsupported CACHE_DRIVER: {driver!r}.")
    return CacheManager(stores, clock=clock_proxy)
