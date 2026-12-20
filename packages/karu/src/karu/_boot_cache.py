"""Cache configuration validation and lazy CacheManager builder for App."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping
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
    raw_stores = opts.cache_stores
    if raw_stores is not None:
        if callable(raw_stores):
            return
        if not isinstance(raw_stores, Mapping):
            errors.append(
                TypeError(
                    "Options.cache_stores must be a Mapping, callable, or None, "
                    f"got {type(raw_stores).__name__}."
                )
            )
            return
        if raw_stores:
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


def _build_redis_cache_store(app: Any, clock: Any, *, required: bool = True) -> Any | None:
    url = app.config.cache.url.get_secret_value().strip()
    if url and "cache" not in app.redis.names():
        app.redis.add("cache", url)
    names = app.redis.names()
    conn_name = "cache" if "cache" in names else ("default" if "default" in names else None)
    if conn_name is None:
        if not required:
            return None
        raise ValueError(
            "CACHE_DRIVER is 'redis' but no Redis connection is configured "
            "(set CACHE_URL or REDIS_URL, or pass options.redis_urls)."
        )
    from karu.redis.stores import RedisCacheStore

    prefix = app.config.cache.prefix.rstrip(":") + ":"
    return RedisCacheStore(app.redis.from_(conn_name), prefix=prefix, clock=clock)


def _build_failover_store(app: Any, clock_proxy: Any, memory_cls: Any) -> Any:
    from karu.cache.file_store import FileStore
    from karu.cache.stores_extra import FailoverStore

    redis_store = _build_redis_cache_store(app, clock_proxy, required=False)
    cache_dir = _resolve_cache_dir(app)
    file_store: Any | None = None
    try:
        file_store = FileStore(cache_dir, clock=clock_proxy)
    except OSError as exc:
        role = "primary" if redis_store is None else "fallback"
        _logger.warning(
            "Failover cache %s initialization failed at %s; using memory store: %s",
            role,
            cache_dir,
            exc,
        )
    if redis_store is not None:
        secondary = file_store if file_store is not None else memory_cls(clock=clock_proxy)
        # Keep locks on Redis only so outages fail closed instead of splitting ownership.
        return FailoverStore(redis_store, secondary, failover_locks=False)
    if file_store is not None:
        return FailoverStore(file_store, memory_cls(clock=clock_proxy))
    return memory_cls(clock=clock_proxy)


def _call_store_factory(factory: Any, app: Any) -> Any:
    try:
        params = list(inspect.signature(factory).parameters.values())
    except (TypeError, ValueError):
        return factory(app)
    if not params:
        return factory()
    positional = [
        p
        for p in params
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        )
    ]
    if positional:
        return factory(app)
    kw_only = [p for p in params if p.kind is inspect.Parameter.KEYWORD_ONLY]
    if any(p.name == "app" for p in kw_only):
        return factory(app=app)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return factory()
    return factory(app)


def _resolve_cache_stores(app: Any) -> dict[str, Any] | None:
    raw = app.options.cache_stores
    if raw is None:
        return None
    if callable(raw):
        resolved = _call_store_factory(raw, app)
        if not isinstance(resolved, Mapping):
            raise TypeError(
                "Options.cache_stores factory must return a Mapping, "
                f"got {type(resolved).__name__}."
            )
        return dict(resolved) if resolved else None
    if not isinstance(raw, Mapping):
        raise TypeError(
            f"Options.cache_stores must be a Mapping, callable, or None, got {type(raw).__name__}."
        )
    return dict(raw) if raw else None


def build_cache(app: Any) -> Any:
    """Create the per-App CacheManager honoring options.cache_stores and CACHE_DRIVER."""
    from karu._boot_runtime import AppClockProxy
    from karu.cache.manager import CacheManager
    from karu.cache.stores_local import MemoryStore

    clock_proxy = AppClockProxy(app)
    stores = _resolve_cache_stores(app)
    if stores is None:
        driver = str(app.config.cache.driver).strip().lower()
        if driver == "redis":
            stores = {"default": _build_redis_cache_store(app, clock_proxy, required=True)}
        elif driver == "database":
            from karu.cache.database import DatabaseStore

            stores = {"default": DatabaseStore(app.db, clock=clock_proxy)}
        elif driver == "file":
            from karu.cache.file_store import FileStore

            stores = {"default": FileStore(_resolve_cache_dir(app), clock=clock_proxy)}
        elif driver == "failover":
            stores = {"default": _build_failover_store(app, clock_proxy, MemoryStore)}
        elif driver == "discard":
            from karu.cache.stores_extra import DiscardStore

            stores = {"default": DiscardStore()}
        elif driver == "memory":
            stores = {"default": MemoryStore(clock=clock_proxy)}
        else:
            raise ValueError(f"Unsupported CACHE_DRIVER: {driver!r}.")
    return CacheManager(stores, clock=clock_proxy)
