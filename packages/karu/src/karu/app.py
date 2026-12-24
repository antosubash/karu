"""Pure ASGI 3.0 Karu application container with aggregated boot validation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self, cast

from karu import _boot, _boot_lifecycle, _boot_phase5, _boot_phase6, _boot_runtime, _boot_tools
from karu._internal.clock import SystemClock
from karu._internal.errors import KaruError, StartupError
from karu._internal.protocols import Clock, NoOpTracer, TelemetryTracer
from karu._internal.scope import UnitScope, enter_unit, require_app
from karu.background import BackgroundFn, BackgroundGroup
from karu.broadcast import _boot as _boot_broadcast
from karu.config.env import Env, read_env
from karu.config.models import Config, from_env
from karu.crypt.encrypter import Encrypter
from karu.event.dispatcher import Dispatcher
from karu.feature.manager import FeatureManager
from karu.log.stdlib import forward_stdlib_logs
from karu.middleware.base import MiddlewareStacks
from karu.options import Options
from karu.package import Registrar
from karu.routing.matcher import CompiledRouter, RouteTableEntry
from karu.urls.generator import Generator
from karu.web.body import ASGIReceive
from karu.web.errors import Errors
from karu.web.kernel import Kernel
from karu.web.send import ASGISend

if TYPE_CHECKING:
    from karu.auth.social.providers import SocialManager
    from karu.cache.manager import CacheManager
    from karu.db import DB
    from karu.hash.hasher import Hasher
    from karu.i18n.catalog import Translations
    from karu.metrics.collectors import BuiltinMetrics
    from karu.metrics.registry import MetricsRegistry
    from karu.rate.limiter import RateLimiter
    from karu.redis.connections import Connections

__all__ = ["App", "services_of"]


def _base_path(opts: Options) -> Path | None:
    return Path(opts.base_path) if opts.base_path is not None else None


class App(
    _boot_phase6.Phase6AppMixin,
    _boot_runtime.Phase4AppMixin,
    _boot_phase5.Phase5AppMixin,
    _boot_broadcast.BroadcastAppMixin,
    _boot_tools.ToolsAppMixin,
):
    """Self-contained Karu ASGI 3.0 application with zero global mutable state."""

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
        compiled_router = _boot.register_and_validate_routes(opts, self.config, registrar, errors)
        commands, services_map = _boot.validate_commands_and_services(opts, registrar, errors)
        migrations, listeners, query_listeners = _boot.validate_migrations_and_listeners(
            opts, registrar, errors
        )
        seeders, morphs = _boot.validate_seeders_and_morphs(opts, registrar, errors)
        jobs, ticks, queue_conns = _boot.validate_jobs_and_schedule(opts, registrar, errors)
        feature_defs = _boot.validate_features(opts, registrar, errors)

        app_logger, encrypter, proxies = _boot_runtime.init_core_services(
            opts, self.config, self.env, registrar, errors
        )
        _boot_phase5.validate_queue_config(opts, self.config, queue_conns, errors, jobs)
        _boot_phase5.validate_queued_listeners(listeners, queue_conns, errors)
        _boot_phase6.validate_phase6_config(opts, self.config, registrar, errors)
        _boot_broadcast.validate_broadcast_config(opts, self.config, errors)

        otel_config: Any = None
        resolved_tracer: TelemetryTracer = NoOpTracer()
        if opts.tracer is not None:
            from karu.tracing.otel import OTelConfig

            if isinstance(opts.tracer, OTelConfig):
                try:
                    opts.tracer.validate()
                    otel_config = opts.tracer
                except ValueError as exc:
                    errors.append(exc)
            else:
                resolved_tracer = opts.tracer
        elif self.config.tracing.enabled:
            from karu.tracing.otel import OTelConfig

            env_otel = OTelConfig(
                service_name=self.config.tracing.service_name,
                otlp_endpoint=self.config.tracing.endpoint or None,
                headers=self.config.tracing.headers,
                sample_ratio=self.config.tracing.sample_ratio,
            )
            try:
                env_otel.validate()
                otel_config = env_otel
            except ValueError as exc:
                errors.append(exc)

        from karu._boot_v020 import build_translations, resolve_metrics_config

        translations: Any = None
        try:
            translations = build_translations(self, registrar)
        except (KaruError, ValueError) as exc:
            errors.append(exc)

        errors.extend(self.env.errors[drained:])
        if errors:
            raise StartupError(errors)

        if otel_config is not None:
            from karu.tracing.otel import OTelTracer

            try:
                resolved_tracer = OTelTracer.from_config(otel_config)
            except (ImportError, ValueError) as exc:
                raise StartupError([exc]) from exc

        self.logger: Any = app_logger
        self.translations: Translations = translations
        self.encrypter: Encrypter | None = encrypter
        self.clock: Clock = SystemClock()
        self.tracer: TelemetryTracer = resolved_tracer
        self.metrics: MetricsRegistry | None = None
        self._builtin_metrics: BuiltinMetrics | None = None
        resolved_metrics = resolve_metrics_config(opts, self.config)
        if resolved_metrics is not None:
            from karu.metrics.collectors import setup_app_metrics

            self.metrics, self._builtin_metrics = setup_app_metrics(self, resolved_metrics)
        self.error_reporter: _boot_runtime.AppErrorReporter = _boot_runtime.AppErrorReporter(self)
        self.commands: tuple[Any, ...] = commands
        self.migrations: tuple[Any, ...] = migrations
        self.seeders: tuple[Any, ...] = seeders
        self.morphs: Mapping[str, type[Any]] = morphs
        self._query_listeners: tuple[Any, ...] = query_listeners
        self._db: Any = opts.db
        self._owns_db: bool = False
        self._redis: Any = None
        self._cache: Any = None
        self._hasher: Any = None
        self._rate_limiter: Any = None
        self._social: Any = None
        _boot_runtime.init_phase4_state(self, registrar)
        self._session_store: Any = opts.session_store
        self.users: Any = opts.users
        self.password_rule: Any = opts.password_rule
        self.events: Dispatcher = Dispatcher()
        for reg in listeners:
            self.events.add(reg)
        self._feature_defs: Mapping[str, Any] = feature_defs
        self._features: FeatureManager | None = None
        _boot_phase5.init_phase5_state(self, registrar, jobs, ticks, queue_conns)
        _boot_phase6.init_phase6_state(self, registrar)
        _boot_broadcast.init_broadcast_state(self, registrar)
        self._hooks_to_stop = self._shutdown_hooks
        self._services: dict[type[Any], Any] = services_map
        self._router: CompiledRouter = compiled_router
        self._middleware: MiddlewareStacks = stacks
        self._urls: Generator = Generator(
            self.config.app.url,
            route_resolver=compiled_router.resolve_named,
            encrypter=encrypter,
            clock=_boot_runtime.AppClockProxy(self),
        )
        self._proxies: Any = proxies
        self.stop_event: asyncio.Event = asyncio.Event()
        self._background: BackgroundGroup = BackgroundGroup(self)
        self._errors: Errors | None = _boot.merge_errors(registrar.error_configs, opts.errors)
        self._exit_stack: AsyncExitStack | None = None
        self._started = False
        self._undo_log_forwarding: Callable[[], None] | None = None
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
        return cast("DB", _boot_runtime.attach_morphs(self._db, self.morphs))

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
    def social(self) -> SocialManager:
        if self._social is None:
            self._social = _boot_runtime.build_social(self)
        return self._social

    @property
    def features(self) -> FeatureManager:
        if self._features is None:
            from karu._boot_v020 import build_feature_manager

            self._features = build_feature_manager(self)
        return self._features

    def swap_features(self, manager: FeatureManager) -> FeatureManager:
        """Replace this App's FeatureManager and return the previous one."""
        previous = self.features
        self._features = manager
        return previous

    def set_clock(self, clock: Clock) -> None:
        """Bind a new Clock (used by TestClient for deterministic travel/freeze)."""
        self.clock = clock

    async def _startup(self, *, hooks: bool = True) -> None:
        """Bring the app up; never starts ticks. ``hooks=False`` skips on_startup/on_shutdown."""
        if self._started:
            return
        await _boot_lifecycle.start_app(self, hooks=hooks)

    async def _serve_startup(self) -> None:
        """ASGI lifespan startup: `_startup` plus in-process ticks (HTTP server processes)."""
        if self._undo_log_forwarding is None:
            self._undo_log_forwarding = forward_stdlib_logs(self)
        try:
            await self._startup()
            _boot_lifecycle.warn_wildcard_proxies(self)
            self.start_ticks("serve")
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
            await _boot_phase5.shutdown_phase5(self)
            await self._background.shutdown(self.config.server.shutdown_timeout)
        finally:
            if self._exit_stack is not None:
                stack, self._exit_stack = self._exit_stack, None
                with contextlib.suppress(Exception):
                    await stack.aclose()
            await _boot_runtime.shutdown_runtime(self)
            self._shutdown_tracer()
            self._started = False
            self._stop_log_forwarding()
            self._close_logger_sink()

    def _shutdown_tracer(self) -> None:
        shutdown_fn = getattr(self.tracer, "shutdown", None)
        if callable(shutdown_fn):
            with contextlib.suppress(Exception):
                shutdown_fn()
            return
        flush_fn = getattr(self.tracer, "force_flush", None)
        if callable(flush_fn):
            with contextlib.suppress(Exception):
                flush_fn()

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
        await self._kernel(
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


def services_of[T](cls: type[T]) -> T:
    """Resolve a registered service of exact type cls from the active UnitScope's App."""
    app: App = require_app("karu.services_of")
    return app.services_of(cls)
