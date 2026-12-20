"""Lazy Phase 3 runtime builders and shutdown hooks owned by App."""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any

_logger = logging.getLogger("karu.runtime")

__all__ = [
    "AppClockProxy",
    "AppErrorReporter",
    "Phase4AppMixin",
    "build_cache",
    "build_hasher",
    "build_rate_limiter",
    "build_redis",
    "build_social",
    "init_core_services",
    "init_phase4_state",
    "shutdown_runtime",
]


def _validate_cache_config(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.cache_stores:
        return
    driver = str(cfg.cache.driver).strip().lower()
    if driver in ("memory", "database"):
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
        elif driver == "database":
            from karu.cache.database import DatabaseStore

            stores = {"default": DatabaseStore(app.db, clock=app.clock)}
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


def _resolve_app_dir(app: Any, raw_path: str) -> Path:
    path = Path(raw_path)
    root = getattr(getattr(app, "env", None), "root", None)
    return Path(root) / path if not path.is_absolute() and root is not None else path


def init_phase4_state(app: Any, registrar: Any) -> None:
    app._view_namespaces = dict(registrar.view_namespaces)
    app._vendor_asset_dirs = dict(registrar.vendor_asset_dirs)
    app._views = app._vendor_assets = app._vite = app._head_config = app._inertia = None


def _build_phase4(app: Any, attr: str) -> Any:
    if attr == "head_config":
        from karu.head.models import HeadConfig

        opt = app.options.head
        return opt if isinstance(opt, HeadConfig) else HeadConfig(site_name=app.config.app.name)
    if attr == "vendor_assets":
        from karu.view.assets import VendorAssets

        assets = VendorAssets()
        for ns, path in app._vendor_asset_dirs.items():
            assets.register(ns, path)
        return assets
    if attr == "vite":
        from karu.vite.vite import Vite

        raw = app.options.public_path or app.config.views.public_path
        return Vite(_resolve_app_dir(app, raw), app_env=app.config.app.env)
    if attr == "views":
        from karu.head.head import Head
        from karu.view.engine import ViewEngine

        raw = app.options.views_path or app.config.views.path
        engine = ViewEngine(
            _resolve_app_dir(app, raw), app_env=app.config.app.env, debug=app.config.app.debug
        )
        for ns, path in app._view_namespaces.items():
            engine.register_namespace(ns, path)
        engine.register_function("head", lambda: Head(app.head_config))
        engine.register_function("vite", app.vite.tags)
        engine.register_function("vite_react_refresh", app.vite.react_refresh)
        engine.register_function("vendor_asset", app.vendor_assets.asset_url)
        if app.options.configure_views is not None:
            app.options.configure_views(engine)
        return engine
    from karu.inertia.render import build_inertia_manager

    return build_inertia_manager(app)


class Phase4AppMixin:
    """Lazy Phase 4 runtime properties mixed into App to keep app.py under 300 lines."""

    _views: Any
    _vendor_assets: Any
    _vite: Any
    _head_config: Any
    _inertia: Any

    @property
    def views(self) -> Any:
        if self._views is None:
            self._views = _build_phase4(self, "views")
        return self._views

    @property
    def vendor_assets(self) -> Any:
        if self._vendor_assets is None:
            self._vendor_assets = _build_phase4(self, "vendor_assets")
        return self._vendor_assets

    @property
    def vite(self) -> Any:
        if self._vite is None:
            self._vite = _build_phase4(self, "vite")
        return self._vite

    @property
    def head_config(self) -> Any:
        if self._head_config is None:
            self._head_config = _build_phase4(self, "head_config")
        return self._head_config

    @property
    def inertia(self) -> Any:
        if self._inertia is None:
            self._inertia = _build_phase4(self, "inertia")
        return self._inertia


async def shutdown_runtime(app: Any) -> None:
    """Close lazy Phase 3/5/6 resources safely: ticks -> http -> cache -> redis -> hasher -> db."""
    from karu._boot_phase5 import shutdown_phase5
    from karu._boot_phase6 import shutdown_phase6

    await shutdown_phase5(app)
    await shutdown_phase6(app)
    errors: list[tuple[str, Exception]] = []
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
