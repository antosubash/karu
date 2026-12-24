"""Lazy Phase 3 runtime builders and shutdown hooks owned by App."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from karu._boot_cache import build_cache
from karu._boot_cache import validate_cache_config as _validate_cache_config
from karu._boot_reporter import AppErrorReporter
from karu._internal.fs import resolve_app_dir
from karu.config._paths import unsupported_db_scheme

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


def _validate_db_urls(opts: Any, cfg: Any, errors: list[Exception]) -> None:
    if opts.db is not None:
        return
    urls = {"DB_URL": (cfg.database.url,), "DB_READ_URLS": cfg.database.read_urls}
    for name, values in urls.items():
        for value in values:
            scheme = unsupported_db_scheme(value.get_secret_value())
            if scheme is None:
                continue
            # Without "://" the value is not a URL and may hold a password: don't print it.
            shown = f"scheme {scheme!r}" if "://" in value.get_secret_value() else "value"
            errors.append(
                ValueError(f"Unsupported {name} {shown}. Use sqlite:// or postgresql://.")
            )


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
        app_logger = create_logger(
            cfg.log,
            env=cfg.app.env,
            handlers=log_handlers,
            root=env.root,
            extra_processors=opts.log_extra_processors,
            extra_secret_keys=opts.log_secret_keys,
        )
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
    """Create the per-App Connections registry from REDIS_URL and options.redis_urls."""
    from karu.redis.connections import Connections

    default_url = app.config.redis.url.get_secret_value().strip() or None
    return Connections(
        app.options.redis_urls or None,
        default_url=default_url,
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

    limiter = RateLimiter(app.cache.use(), clock=app.clock)
    for name, fn in app._rate_limiter_rules.items():
        limiter.for_(name, fn)
    return limiter


def build_social(app: Any) -> Any:
    """Create the per-App SocialManager populated from options.social_providers."""
    from karu.auth.social.providers import SocialManager

    opt = app.options.social_providers
    providers = opt(app.config) if callable(opt) else opt
    return SocialManager(providers or None)


def init_phase4_state(app: Any, registrar: Any) -> None:
    app._view_namespaces = dict(registrar.view_namespaces)
    app._vendor_asset_dirs = dict(registrar.vendor_asset_dirs)
    app._rate_limiter_rules = dict(getattr(registrar, "rate_limiter_items", {}))
    app._startup_hooks = tuple(getattr(registrar, "startup_hooks", ()))
    app._shutdown_hooks = tuple(getattr(registrar, "shutdown_hooks", ()))
    app._user_shutdown_hooks = app._shutdown_hooks
    app._startup_hook_owners = tuple(registrar.startup_hook_owners)
    app._shutdown_hook_owners = tuple(registrar.shutdown_hook_owners)
    app._startup_hooks_ran = True
    app._unreached_owners = frozenset()
    app._shutdown_hooks_armed = True
    app._views = app._vendor_assets = app._vite = app._head_config = app._inertia = None


def _build_phase4(app: Any, attr: str) -> Any:
    if attr == "head_config":
        from karu.head.models import HeadConfig

        opt = app.options.head
        if callable(opt):
            return opt(app.config)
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
        return Vite(resolve_app_dir(app, raw), app_env=app.config.app.env)
    if attr == "views":
        from karu.head.head import Head
        from karu.view._head_global import HeadGlobal
        from karu.view.engine import ViewEngine

        raw = app.options.views_path or app.config.views.path
        engine = ViewEngine(
            resolve_app_dir(app, raw), app_env=app.config.app.env, debug=app.config.app.debug
        )
        for ns, path in app._view_namespaces.items():
            engine.register_namespace(ns, path)
        engine.register_function("head", HeadGlobal(lambda: Head(app.head_config)))
        engine.register_function("vite", app.vite.tags)
        engine.register_function("vite_react_refresh", app.vite.react_refresh)
        engine.register_function("vendor_asset", app.vendor_assets.asset_url)
        if app.options.configure_views is not None:
            app.options.configure_views(engine)
        return engine
    from karu.inertia.render import build_inertia_manager

    return build_inertia_manager(app)


class Phase4AppMixin:
    """Lazy Phase 4 runtime properties mixed into App to keep app.py focused and concise."""

    @property
    def session_guard(self) -> Any:
        """Default ``SessionGuard`` derived from ``Options.users`` (declare users once)."""
        from karu.auth.default_guard import default_session_guard

        return default_session_guard(self)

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
    """Close hooks and lazy resources: hooks -> ticks -> http -> cache -> redis -> hasher -> db."""
    from karu._boot_phase5 import shutdown_phase5
    from karu._boot_phase6 import shutdown_phase6

    errors: list[tuple[str, Exception]] = []
    hooks = (
        tuple(getattr(app, "_shutdown_hooks", ()))
        if getattr(app, "_shutdown_hooks_armed", True)
        else ()
    )
    app._shutdown_hooks_armed = False
    if not getattr(app, "_startup_hooks_ran", True):
        user = getattr(app, "_user_shutdown_hooks", ())
        hooks = tuple(h for h in hooks if h not in user)
    elif hooks and getattr(app, "_unreached_owners", None):
        # Hooks added by the framework come first, so owners line up with the tail.
        first_user = len(hooks) - len(app._shutdown_hook_owners)
        owners = (*(object() for _ in range(first_user)), *app._shutdown_hook_owners)
        hooks = tuple(
            h for h, owner in zip(hooks, owners, strict=True) if owner not in app._unreached_owners
        )
    if hooks:
        async with app.scope():
            for hook in reversed(hooks):
                try:
                    outcome = hook()
                    if inspect.isawaitable(outcome):
                        await outcome
                except Exception as exc:
                    _logger.exception("Error executing shutdown hook.")
                    errors.append(("shutdown_hook", exc))
    await shutdown_phase5(app)
    await shutdown_phase6(app)
    for attr in (
        "_features",
        "_storage",
        "_rate_limiter",
        "_social",
        "_views",
        "_vite",
        "_inertia",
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
