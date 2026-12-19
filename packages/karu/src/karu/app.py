"""Pure ASGI 3.0 Karu application container with aggregated boot validation."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Any, Self, cast

from karu._boot import (
    build_middleware_stacks,
    merge_errors,
    normalize_log_handlers,
    register_and_validate_routes,
    validate_commands_and_services,
    validate_migrations_and_listeners,
    validate_seeders_and_morphs,
)
from karu._internal.clock import SystemClock
from karu._internal.errors import StartupError
from karu._internal.protocols import Clock, NoOpTracer, TelemetryTracer
from karu._internal.scope import UnitScope, enter_unit, require_app
from karu.background import BackgroundFn, BackgroundGroup
from karu.config.env import Env, read_env
from karu.config.models import Config, from_env
from karu.crypt.encrypter import Encrypter
from karu.crypt.types import CryptError
from karu.event.dispatcher import Dispatcher
from karu.log.logger import create_logger, wrap
from karu.middleware.base import MiddlewareStacks
from karu.options import Options
from karu.package import Registrar
from karu.routing.matcher import CompiledRouter, RouteTableEntry
from karu.urls.generator import Generator
from karu.web.body import ASGIReceive
from karu.web.errors import Errors
from karu.web.kernel import Kernel
from karu.web.proxy import Proxies, parse_proxies
from karu.web.send import ASGISend

__all__ = ["App", "services_of"]


class _AppClockProxy:
    """Delegates clock lookups to the owning App so TestClient travel/freeze applies to URLs."""

    __slots__ = ("_app",)

    def __init__(self, app: App) -> None:
        self._app = app

    def now(self) -> Any:
        return self._app.clock.now()


class _AppErrorReporter:
    """Default ErrorReporterProtocol implementation logging to the App's own logger."""

    def __init__(self, app: App) -> None:
        self._app = app

    async def report(self, exc: BaseException, **context: Any) -> None:
        app_logger = self._app.logger
        if app_logger is None:
            return
        with contextlib.suppress(Exception):
            app_logger.error("app.error", error_type=type(exc).__name__, error=str(exc), **context)


class App:
    """Self-contained Karu ASGI 3.0 application with zero global mutable state."""

    def __init__(self, options: Options | None = None) -> None:
        opts = Options() if options is None else options
        errors: list[Exception] = []

        self.options = opts
        self.env: Env = opts.env if opts.env is not None else read_env()
        cfg = opts.config if opts.config is not None else from_env(self.env)
        if opts.configure is not None:
            try:
                updated = opts.configure(cfg, self.env)
                if isinstance(updated, Config):
                    cfg = updated
            except Exception as exc:
                errors.append(exc)
        errors.extend(self.env.errors)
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

        stacks = build_middleware_stacks(opts, self.config, registrar, errors)
        compiled_router = register_and_validate_routes(opts, self.config, registrar, errors)
        commands, services_map = validate_commands_and_services(opts, registrar, errors)
        migrations, listeners, query_listeners = validate_migrations_and_listeners(
            opts, registrar, errors
        )
        seeders, morphs = validate_seeders_and_morphs(opts, registrar, errors)

        log_handlers = (*registrar.log_handlers, *normalize_log_handlers(opts.log_handler))
        if opts.logger is not None:
            app_logger = opts.logger
            for handler in log_handlers:
                app_logger = wrap(app_logger, handler)
        else:
            app_logger = create_logger(
                self.config.log, env=self.config.app.env, handlers=log_handlers, root=self.env.root
            )

        encrypter: Encrypter | None = None
        if self.config.app.key.get_secret_value().strip():
            try:
                encrypter = Encrypter(self.config.app.key, self.config.app.previous_keys)
            except (ValueError, CryptError) as exc:
                errors.append(exc)

        proxies: Proxies | None = None
        try:
            proxies = parse_proxies(*self.config.server.trusted_proxies)
        except ValueError as exc:
            errors.append(exc)

        if errors:
            raise StartupError(errors)

        self.logger: Any = app_logger
        self.encrypter: Encrypter | None = encrypter
        self.clock: Clock = SystemClock()
        self.tracer: TelemetryTracer = opts.tracer if opts.tracer is not None else NoOpTracer()
        self.error_reporter: _AppErrorReporter = _AppErrorReporter(self)
        self.commands: tuple[Any, ...] = commands
        self.migrations: tuple[Any, ...] = migrations
        self.seeders: tuple[Any, ...] = seeders
        self.morphs: Mapping[str, type[Any]] = morphs
        self._query_listeners: tuple[Any, ...] = query_listeners
        self._db: Any = opts.db
        self._owns_db: bool = False
        self.events: Dispatcher = Dispatcher()
        for ev_type, handler, after_commit in listeners:
            self.events.listen(ev_type, handler, after_commit=after_commit)
        self._services: dict[type[Any], Any] = services_map
        self._router: CompiledRouter = compiled_router
        self._middleware: MiddlewareStacks = stacks
        self._urls: Generator = Generator(
            self.config.app.url,
            route_resolver=compiled_router.resolve_named,
            encrypter=encrypter,
            clock=_AppClockProxy(self),
        )
        self.stop_event: asyncio.Event = asyncio.Event()
        self._background: BackgroundGroup = BackgroundGroup(self)
        self._errors: Errors | None = merge_errors(registrar.error_configs, opts.errors)
        self._exit_stack: AsyncExitStack | None = None
        self._started = False
        self._kernel = Kernel(
            self,
            compiled_router,
            stacks,
            proxies=proxies,
            errors=self._errors,
            health_path=opts.routes.health,
            lifespan_startup=self._startup,
            lifespan_shutdown=self._shutdown,
        )

    @property
    def urls(self) -> Generator:
        return self._urls

    @property
    def db(self) -> Any:
        if self._db is None:
            from karu.db import open_db

            self._db = open_db(
                self.config.database,
                password_provider=self.options.db_password,
                query_listeners=self._query_listeners,
            )
            self._owns_db = True
        return self._db

    def migrator(self) -> Any:
        from karu.migrate.migration import Migrator

        clk = _AppClockProxy(self)
        return Migrator(self.db, self.migrations, schema_dump=self.options.schema_dump, clock=clk)

    def seeder(self, *, mute_events: bool = False) -> Any:
        from karu.seed.seeder import SeedRunner

        return SeedRunner(self.db, self.seeders, mute_events=mute_events, events=self.events)

    def set_clock(self, clock: Clock) -> None:
        """Bind a new Clock (used by TestClient for deterministic travel/freeze)."""
        self.clock = clock

    async def _startup(self) -> None:
        if self._started:
            return
        self.stop_event.clear()
        self._background.reopen()
        self._exit_stack = AsyncExitStack()
        await self._exit_stack.__aenter__()
        self._started = True

    async def _shutdown(self) -> None:
        self.stop_event.set()
        await self._background.shutdown(self.config.server.shutdown_timeout)
        if self._exit_stack is not None:
            stack, self._exit_stack = self._exit_stack, None
            await stack.aclose()
        if self._owns_db and self._db is not None:
            db, self._db, self._owns_db = self._db, None, False
            await db.close()
        self._started = False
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
        await self._kernel(
            cast(dict[str, Any], scope),
            cast(ASGIReceive, receive),
            cast(ASGISend, send),
        )

    def services_of[T](self, cls: type[T]) -> T:
        """Return the registered service matching exact type cls."""
        found = self._services.get(cls)
        if found is None:
            raise KeyError(f"Service {cls.__qualname__} is not registered on this App.")
        return found

    def scope(self, *, with_finish: bool = True) -> AbstractAsyncContextManager[UnitScope]:
        """Enter an isolated UnitScope bound to this App."""
        rep = self.error_reporter
        return enter_unit(self, clock=self.clock, with_finish=with_finish, reporter=rep)

    def background(self, fn: BackgroundFn) -> None:
        """Schedule post-commit background work tracked by this App."""
        self._background.spawn(fn)

    async def wait_background(self, timeout: float | None = None) -> bool:
        """Await pending background tasks registered on this App."""
        return await self._background.wait(timeout=timeout)

    async def close(self) -> None:
        """Drain background tasks and release application resources."""
        await self._shutdown()

    def route_entries(self) -> list[RouteTableEntry]:
        """Return compiled route entries suitable for CLI `route:list`."""
        return self._router.table()

    def url_for(self, name: str, *params: Any, **named: Any) -> str:
        """Build an absolute URL for a named route."""
        return self._urls.route(name, *params, **named)


def services_of[T](cls: type[T]) -> T:
    """Resolve a registered service of exact type cls from the active UnitScope's App."""
    app: App = require_app("karu.services_of")
    return app.services_of(cls)
