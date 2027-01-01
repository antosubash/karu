"""Pure ASGI 3.0 Karu application container with aggregated boot validation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, cast

from karu import (
    _boot,
    _boot_checks,
    _boot_frontend,
    _boot_lifecycle,
    _boot_queue,
    _boot_runtime,
    _boot_services,
    _boot_state_checks,
    _boot_tools,
    _boot_tracing,
)
from karu._internal.clock import AppClockProxy, SystemClock
from karu._internal.errors import KaruError, StartupError
from karu._internal.protocols import Clock, TelemetryTracer
from karu._internal.scope import UnitScope, enter_unit, require_app
from karu.background import BackgroundFn, BackgroundGroup
from karu.broadcast import _boot as _boot_broadcast
from karu.config.env import Env, read_env
from karu.config.models import Config, from_env
from karu.crypt.encrypter import Encrypter
from karu.event.dispatcher import Dispatcher
from karu.log.stdlib import forward_stdlib_logs
from karu.middleware.base import MiddlewareStacks
from karu.options import Options
from karu.package import Hook, Registrar
from karu.routing.matcher import CompiledRouter, RouteTableEntry
from karu.urls.generator import Generator
from karu.web.body import ASGIReceive
from karu.web.errors import Errors
from karu.web.kernel import Kernel
from karu.web.send import ASGISend

if TYPE_CHECKING:
    from karu.auth.social.providers import SocialManager
    from karu.auth.tokens import ApiTokens
    from karu.brand.css import ThemeStylesheet
    from karu.brand.models import Brand
    from karu.cache.manager import CacheManager
    from karu.db import DB
    from karu.hash.hasher import Hasher
    from karu.i18n.catalog import Translations
    from karu.metrics.collectors import BuiltinMetrics
    from karu.metrics.registry import MetricsRegistry
    from karu.pwa.runtime import PwaRuntime
    from karu.rate.limiter import RateLimiter
    from karu.redis.connections import Connections

__all__ = ["App", "services_of"]


def _base_path(opts: Options) -> Path | None:
    return Path(opts.base_path) if opts.base_path is not None else None


class App(
    _boot_services.ServicesAppMixin,
    _boot_frontend.FrontendAppMixin,
    _boot_queue.QueueAppMixin,
    _boot_broadcast.BroadcastAppMixin,
    _boot_tools.ToolsAppMixin,
):
    """Self-contained Karu ASGI 3.0 application with zero global mutable state."""

    _shutdown_hooks: tuple[Hook, ...]
    _hooks_to_stop: tuple[Hook, ...]  # what the next shutdown runs

    def __init__(self, options: Options | None = None) -> None:
        opts = Options() if options is None else options
        errors: list[Exception] = []

        self.options = opts
        self.env: Env = opts.env if opts.env is not None else read_env(_base_path(opts))
        cfg = opts.config if opts.config is not None else from_env(self.env)
        if opts.configure is not None:
            try:
                updated = opts.configure(cfg, self.env)
                if isinstance(updated, Config):
                    cfg = updated
            except Exception as exc:
                errors.append(exc)
        self.config: Config = cfg

        registrar = Registrar(self.env, self.config)
        for pkg in opts.packages:
            registrar.run_package(pkg)
        if opts.register is not None:
            try:
                opts.register(registrar)
            except Exception as exc:
                errors.append(exc)
        errors.extend(registrar.problems)
        # Drain env parse errors only after config, packages and register() have all read the env.
        drained = len(self.env.errors)
        errors.extend(self.env.errors)

        stacks = _boot.build_middleware_stacks(opts, self.config, registrar, errors)
        asgi_middleware = _boot.validate_asgi_middleware(opts, registrar, errors)
        compiled_router, pwa = _boot.register_and_validate_routes(
            opts, self.config, registrar, errors, stacks
        )
        commands, services_map = _boot.validate_commands_and_services(opts, registrar, errors)
        migrations, listeners, query_listeners = _boot.validate_migrations_and_listeners(
            opts, registrar, errors
        )
        seeders = _boot.validate_seeders(opts, registrar, errors)
        jobs, ticks, queue_conns = _boot.validate_jobs_and_schedule(opts, registrar, errors)
        feature_defs = _boot.validate_features(opts, registrar, errors)
        setting_defs = _boot.validate_settings(opts, self.config, registrar, errors)

        app_logger, encrypter, proxies = _boot_runtime.init_core_services(
            opts, self.config, self.env, registrar, errors
        )
        _boot_queue.validate_queue_config(opts, self.config, queue_conns, errors, jobs)
        _boot_queue.validate_queued_listeners(listeners, queue_conns, errors)
        _boot_services.validate_services_config(opts, self.config, registrar, errors)
        _boot_broadcast.validate_broadcast_config(opts, self.config, self.env, registrar, errors)

        self._tracer_source = _boot_tracing.resolve_tracer_config(opts, self.config, errors)

        translations: Any = None
        try:
            translations = _boot_frontend.build_translations(self, registrar)
        except (KaruError, ValueError) as exc:
            errors.append(exc)

        resolved_brand: Any = None
        try:
            resolved_brand = _boot_frontend.build_brand(self)
        except (TypeError, ValueError) as exc:
            errors.append(exc)

        errors.extend(_boot_checks.missing_extras(opts, self.config, self.env, registrar, pwa))
        errors.extend(_boot_checks.multi_node_problems(opts, self.config, self.env, registrar))
        errors.extend(self.env.errors[drained:])
        if errors:
            raise StartupError(errors)

        from karu.brand.css import ThemeStylesheet
        from karu.brand.kolam import Kolam

        self.logger: Any = app_logger
        self._production_problems = _boot_checks.production_problems(
            opts, self.config, self.env, registrar
        )
        self.translations: Translations = translations
        self.brand: Brand = resolved_brand
        self.kolam: Kolam = Kolam.for_name(resolved_brand.name)
        self.theme_stylesheet: ThemeStylesheet = ThemeStylesheet.from_tokens(
            resolved_brand.tokens, kolam_url=self.kolam.url
        )
        self.pwa: PwaRuntime | None = _boot_frontend.build_pwa(self, pwa)
        self.encrypter: Encrypter | None = encrypter
        self.clock: Clock = SystemClock()
        self.tracer: TelemetryTracer = _boot_tracing.build_tracer(
            self._tracer_source, opts.log_secret_keys
        )
        self._tracer_stopped = False
        self.metrics: MetricsRegistry | None = None
        self._builtin_metrics: BuiltinMetrics | None = None
        resolved_metrics = _boot.resolve_metrics_config(opts, self.config)
        if resolved_metrics is not None:
            from karu.metrics.collectors import setup_app_metrics

            self.metrics, self._builtin_metrics = setup_app_metrics(self, resolved_metrics)
        self.error_reporter: _boot_runtime.AppErrorReporter = _boot_runtime.AppErrorReporter(self)
        self.commands: tuple[Any, ...] = commands
        self.migrations: tuple[Any, ...] = migrations
        self.seeders: tuple[Any, ...] = seeders
        self.verify_scenarios: tuple[Any, ...] = tuple(registrar.verify_scenario_items)
        self._query_listeners: tuple[Any, ...] = query_listeners
        self._db: Any = opts.db
        self._owns_db: bool = False
        self._redis: Any = None
        self._cache: Any = None
        self._hasher: Any = None
        self._rate_limiter: Any = None
        self._social: Any = None
        _boot_runtime.init_core_state(self, registrar)
        _boot_frontend.init_frontend_state(self, registrar)
        self._session_store: Any = opts.session_store
        self.users: Any = opts.users
        self.password_rule: Any = opts.password_rule
        self.events: Dispatcher = Dispatcher()
        for reg in listeners:
            self.events.add(reg)
        self._feature_defs: Mapping[str, Any] = feature_defs
        self._setting_defs: Mapping[str, Any] = setting_defs
        _boot_queue.init_queue_state(self, registrar, jobs, ticks, queue_conns)
        _boot_services.init_services_state(self, registrar)
        _boot_broadcast.init_broadcast_state(self, registrar)
        _boot_services.check_storage_mounts(self, compiled_router)
        self._hooks_to_stop = self._shutdown_hooks
        self._services: dict[type[Any], Any] = services_map
        self._router: CompiledRouter = compiled_router
        self._middleware: MiddlewareStacks = stacks
        self._urls: Generator = Generator(
            self.config.app.url,
            route_resolver=compiled_router.resolve_named,
            encrypter=encrypter,
            clock=AppClockProxy(self),
        )
        self._proxies: Any = proxies
        self.stop_event: asyncio.Event = asyncio.Event()
        self._background: BackgroundGroup = BackgroundGroup(self)
        self._errors: Errors | None = _boot.merge_errors(registrar.error_configs, opts.errors)
        self._exit_stack: AsyncExitStack | None = None
        self._started = False
        self.serving = False  # True in a process that answers requests
        self._undo_log_forwarding: Callable[[], None] | None = None
        _boot_checks.warn_setting_names(self)
        _boot_frontend.check_offline_view(self)
        self._kernel = Kernel(
            self,
            compiled_router,
            stacks,
            proxies=proxies,
            errors=self._errors,
            health_path=opts.routes.health,
            ready_path=opts.routes.ready,
            api_prefix=opts.routes.api_prefix,
            lifespan_startup=self._serve_startup,
            lifespan_shutdown=self._shutdown,
        )
        self._asgi_app = _boot.wrap_asgi_middleware(self._kernel, asgi_middleware)

    @property
    def urls(self) -> Generator:
        return self._urls

    @property
    def db(self) -> DB:
        if self._db is None:
            from karu.db import open_db

            self._db = open_db(
                self.config.database,
                password_provider=self.options.db_password,
                query_listeners=self._query_listeners,
            )
            self._owns_db = True
        return self._db

    @property
    def redis(self) -> Connections:
        if self._redis is None:
            self._redis = _boot_runtime.build_redis(self)
        return self._redis

    @property
    def cache(self) -> CacheManager:
        if self._cache is None:
            self._cache = _boot_runtime.build_cache(self)
        return self._cache

    @property
    def hasher(self) -> Hasher:
        if self._hasher is None:
            self._hasher = _boot_runtime.build_hasher(self)
        return self._hasher

    @property
    def rate_limiter(self) -> RateLimiter:
        if self._rate_limiter is None:
            self._rate_limiter = _boot_runtime.build_rate_limiter(self)
        return self._rate_limiter

    @property
    def session_guard(self) -> Any:
        """Default ``SessionGuard`` derived from ``Options.users`` (declare users once)."""
        from karu.auth.default_guard import default_session_guard

        return default_session_guard(self)

    @property
    def api_tokens(self) -> ApiTokens:
        """The API tokens in the app's database, for the users of ``Options.users``."""
        from karu.auth.tokens import ApiTokens

        return ApiTokens(self.db, self.users)

    @property
    def social(self) -> SocialManager:
        if self._social is None:
            self._social = _boot_runtime.build_social(self)
        return self._social

    def set_clock(self, clock: Clock) -> None:
        """Bind a new Clock (used by TestClient for deterministic travel/freeze)."""
        self.clock = clock

    async def _startup(self, *, hooks: bool = True) -> None:
        """Bring the app up; never starts ticks. ``hooks=False`` skips on_startup/on_shutdown."""
        if self._started:
            return
        await _boot_lifecycle.start_app(self, hooks=hooks)

    def check_production(self) -> None:
        """Raise ``StartupError`` when production lacks what a server or worker needs."""
        if self._production_problems:
            raise StartupError(self._production_problems)

    async def _serve_startup(self) -> None:
        """ASGI lifespan startup: `_startup` plus in-process ticks (HTTP server processes)."""
        if self._undo_log_forwarding is None:
            self._undo_log_forwarding = forward_stdlib_logs(self)
        try:
            self.check_production()
            await self._startup()
            _boot_lifecycle.warn_wildcard_proxies(self)
            _boot_checks.warn_risky_settings(self)
            _boot_frontend.warn_weak_colors(self)
            await _boot_state_checks.warn_about_state(self)
            self.start_ticks("serve")
            self.serving = True
        except BaseException:  # also a cancelled startup, which never reaches _shutdown
            self._stop_log_forwarding()
            raise

    def _stop_log_forwarding(self) -> None:
        undo, self._undo_log_forwarding = self._undo_log_forwarding, None
        if undo is not None:
            undo()

    async def _shutdown(self) -> None:
        self.stop_event.set()
        try:
            await _boot_queue.shutdown_queue(self)
            await self._background.shutdown(self.config.server.shutdown_timeout)
        finally:
            if self._exit_stack is not None:
                stack, self._exit_stack = self._exit_stack, None
                with contextlib.suppress(Exception):
                    await stack.aclose()
            await _boot_runtime.shutdown_runtime(self)
            _boot_tracing.stop_tracer(self)
            self._started = False
            self.serving = False
            self._stop_log_forwarding()
            self._close_logger_sink()

    def _close_logger_sink(self) -> None:
        sink = getattr(self.logger, "_logger", None)
        close_fn = getattr(sink, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()

    async def __aenter__(self) -> Self:
        await self._startup()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._shutdown()

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        self.serving = True
        await self._asgi_app(
            cast(dict[str, Any], scope), cast(ASGIReceive, receive), cast(ASGISend, send)
        )

    def services_of[T](self, cls: type[T]) -> T:
        """Return the registered service matching exact type cls."""
        found = self._services.get(cls)
        if found is None:
            raise KeyError(f"Service {cls.__qualname__} is not registered on this App.")
        return found

    def scope(self, *, with_finish: bool = True) -> AbstractAsyncContextManager[UnitScope]:
        """Enter an isolated UnitScope bound to this App."""
        return enter_unit(
            self, clock=self.clock, with_finish=with_finish, reporter=self.error_reporter
        )

    def background(self, fn: BackgroundFn) -> None:
        """Schedule post-commit background work tracked by this App."""
        self._background.spawn(fn)

    async def wait_background(self, timeout: float | None = None) -> bool:
        """Await pending background tasks and ``cache.flexible()`` refreshes on this App."""
        return await self._background.wait_all(self._cache, timeout=timeout)

    async def close(self) -> None:
        """Drain background tasks and release application resources."""
        await self._shutdown()

    def route_entries(self) -> list[RouteTableEntry]:
        """Return compiled route entries suitable for CLI `route:list`."""
        return self._router.table(middleware=self._middleware)

    def url_for(self, name: str, *params: Any, **named: Any) -> str:
        """Build an absolute URL for a named route."""
        return self._urls.route(name, *params, **named)

    @property
    def audit(self) -> Any:
        """Return the per-App AuditManager, built lazily from ``Options.audit``."""
        if getattr(self, "_audit", None) is None:
            from karu.audit.manager import build_audit_manager

            self._audit = build_audit_manager(self)
        return self._audit

    def swap_audit(self, manager: Any) -> Any:
        """Replace this App's AuditManager and return the previous one."""
        previous = self.audit
        self._audit = manager
        return previous


def services_of[T](cls: type[T]) -> T:
    """Resolve a registered service of exact type cls from the active UnitScope's App."""
    app: App = require_app("karu.services_of")
    return app.services_of(cls)
