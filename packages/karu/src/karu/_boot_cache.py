"""Cache configuration validation and lazy CacheManager builder for App."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from karu._internal.callables import call_with_accepted
from karu._internal.choices import one_of
from karu._internal.clock import AppClockProxy
from karu._internal.fs import resolve_app_dir
from karu._internal.redis_config import check_connection, connection_for

_logger = logging.getLogger("karu.runtime")
_CACHE_DRIVERS = ("memory", "redis", "database", "file", "failover", "discard")

__all__ = ["build_cache", "validate_cache_config"]


def _resolve_cache_dir(app: Any) -> Path:
    env = getattr(app, "env", None)
    raw_dir = env.string("CACHE_PATH", "").strip() if env is not None else ""
    return resolve_app_dir(app, raw_dir or "storage/cache", fallback_cwd=True)


def _cache_stores_type_error(raw: Any) -> TypeError:
    return TypeError(
        f"Options.cache_stores must be a Mapping, callable, or None, got {type(raw).__name__}."
    )


def validate_cache_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    """Validate Options.cache_stores type and CACHE_DRIVER against supported drivers."""
    raw_stores = opts.cache_stores
    if raw_stores is not None:
        if callable(raw_stores):
            return
        if not isinstance(raw_stores, Mapping):
            errors.append(_cache_stores_type_error(raw_stores))
            return
        if raw_stores:
            if "default" not in raw_stores:
                errors.append(ValueError("Options.cache_stores must include a 'default' store."))
            return
    driver = cfg.cache.driver
    if driver != "redis" and driver in _CACHE_DRIVERS:
        return
    if driver == "redis":
        check_connection("cache", opts, cfg, errors)
        return
    errors.append(
        ValueError(f"Unsupported CACHE_DRIVER: {driver!r}. Use one of: {one_of(_CACHE_DRIVERS)}.")
    )


def _build_redis_cache_store(app: Any, clock: Any) -> Any:
    conn_name = connection_for("cache", app.redis.names())
    from karu.redis.stores import RedisCacheStore

    prefix = app.config.cache.prefix.rstrip(":") + ":"
    return RedisCacheStore(app.redis.from_(conn_name), prefix=prefix, clock=clock)


def _build_failover_store(app: Any, clock_proxy: Any, memory_cls: Any) -> Any:
    from karu.cache.file_store import FileStore
    from karu.cache.stores_extra import FailoverStore

    has_redis = not {"cache", "default"}.isdisjoint(app.redis.names())
    redis_store = _build_redis_cache_store(app, clock_proxy) if has_redis else None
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
        return FailoverStore(redis_store, secondary)
    if file_store is not None:
        return FailoverStore(file_store, memory_cls(clock=clock_proxy))
    return memory_cls(clock=clock_proxy)


def _call_store_factory(factory: Any, app: Any) -> Any:
    try:
        app_param = inspect.signature(factory).parameters.get("app")
    except (TypeError, ValueError):
        app_param = None
    if app_param is not None and app_param.kind is app_param.KEYWORD_ONLY:
        return factory(app=app)
    return call_with_accepted(factory, app)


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
        raise _cache_stores_type_error(raw)
    return dict(raw) if raw else None


def build_cache(app: Any) -> Any:
    """Create the per-App CacheManager honoring options.cache_stores and CACHE_DRIVER."""
    from karu.cache.manager import CacheManager
    from karu.cache.stores_local import MemoryStore

    clock_proxy = AppClockProxy(app)
    stores = _resolve_cache_stores(app)
    if stores is None:
        driver = app.config.cache.driver
        if driver == "redis":
            stores = {"default": _build_redis_cache_store(app, clock_proxy)}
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
            raise ValueError(
                f"Unsupported CACHE_DRIVER: {driver!r}. Use one of: {one_of(_CACHE_DRIVERS)}."
            )
    return CacheManager(stores, clock=clock_proxy)
