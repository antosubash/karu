"""Package registration, parent-then-child deduplication, and builder auto-wiring."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from karu._internal.protocols import Package
from karu.config.env import Env
from karu.config.models import Config
from karu.log.logger import LogHandler
from karu.web.errors import Errors

__all__ = ["Package", "Registrar", "builder"]


class Registrar:
    """Collects registrations from packages and application hooks during boot."""

    def __init__(self, env: Env, config: Config) -> None:
        self._env = env
        self._config = config
        self._seen_packages: set[type[Any]] = set()
        self._pending_stack: list[list[Any]] = []
        self.web_hooks: list[Callable[..., Any]] = []
        self.api_hooks: list[Callable[..., Any]] = []
        self.bare_hooks: list[Callable[..., Any]] = []
        self.middleware_hooks: list[Callable[..., Any]] = []
        self.command_items: list[Any] = []
        self.service_items: list[Any] = []
        self.migration_items: list[Any] = []
        self.seeder_items: list[Any] = []
        self.morph_items: dict[str, type[Any]] = {}
        self.listener_items: list[Any] = []
        self.job_items: list[Any] = []
        self.tick_items: list[Any] = []
        self.schedule_hooks: list[Callable[..., Any]] = []
        self.queue_connection_items: dict[str, Any] = {}
        self.query_listener_items: list[Any] = []
        self.log_handlers: list[LogHandler] = []
        self.error_configs: list[Errors] = []
        self.view_namespaces: dict[str, Path] = {}
        self.vendor_asset_dirs: dict[str, Path] = {}
        self.disk_items: dict[str, Any] = {}
        self.mailer_items: dict[str, Any] = {}
        self.sms_driver_item: Any = None
        self.slack_driver_item: Any = None
        self.notification_channel_items: dict[str, Any] = {}
        self.searchable_items: list[type[Any]] = []
        self.workflow_items: list[type[Any]] = []
        self.rate_limiter_items: dict[str, Callable[..., Any]] = {}
        self.feature_items: dict[str, Any] = {}
        self.channel_items: list[tuple[str, Callable[..., Any]]] = []
        self.startup_hooks: list[Callable[[], Any]] = []
        self.shutdown_hooks: list[Callable[[], Any]] = []
        self.builders: dict[type[Any], Any] = {}
        self.problems: list[Exception] = []

    @property
    def env(self) -> Env:
        return self._env

    @property
    def config(self) -> Config:
        return self._config

    def packages(self, *pkgs: Package) -> None:
        """Register child packages deduplicated by type, running parent before children."""
        if self._pending_stack:
            self._pending_stack[-1].extend(pkgs)
            return
        for pkg in pkgs:
            self.run_package(pkg)

    def run_package(self, pkg: Any) -> None:
        """Execute a package's register() then immediately process its declared children."""
        pkg_type = type(pkg)
        if pkg_type in self._seen_packages:
            return
        register_fn = getattr(pkg, "register", None)
        if not callable(register_fn):
            self.problems.append(
                TypeError(f"Package {pkg_type.__qualname__} must define a callable register().")
            )
            return
        self._seen_packages.add(pkg_type)
        children: list[Any] = []
        self._pending_stack.append(children)
        try:
            with self._env.attributed(f"Package {pkg_type.__qualname__}"):
                register_fn(self)
        except Exception as exc:
            self.problems.append(exc)
        finally:
            self._pending_stack.pop()
        for child in children:
            self.run_package(child)

    def web(self, fn: Callable[..., Any]) -> None:
        self.web_hooks.append(fn)

    def api(self, fn: Callable[..., Any]) -> None:
        self.api_hooks.append(fn)

    def bare(self, fn: Callable[..., Any]) -> None:
        self.bare_hooks.append(fn)

    def middleware(self, fn: Callable[..., Any]) -> None:
        self.middleware_hooks.append(fn)

    def commands(self, *cmds: Any) -> None:
        self.command_items.extend(cmds)

    def services(self, *svcs: Any) -> None:
        self.service_items.extend(svcs)

    def migrations(self, *migs: Any) -> None:
        self.migration_items.extend(migs)

    def seeders(self, *items: Any) -> None:
        self.seeder_items.extend(items)

    def morphs(self, mapping: Mapping[str, type[Any]]) -> None:
        for alias, cls in mapping.items():
            existing = self.morph_items.get(alias)
            if existing is not None and existing is not cls:
                self.problems.append(
                    ValueError(f"Conflicting morph alias {alias!r}: {existing!r} vs {cls!r}.")
                )
            else:
                self.morph_items[alias] = cls

    def listen(
        self,
        event_type: type[Any],
        handler: Any,
        *,
        after_commit: bool | None = None,
        name: str | None = None,
        queued: bool = False,
        queue: str | None = None,
        connection: str | None = None,
        tries: int | None = None,
        backoff: float | tuple[float, ...] | None = None,
        timeout: float | None = None,
    ) -> None:
        """Register an event listener; ``queued=True`` runs it on a queue worker.

        ``after_commit`` defaults to True for queued listeners and False otherwise.
        ``queue``/``connection``/``tries``/``backoff``/``timeout`` configure the queued job.
        """
        from karu.event.dispatcher import ListenerRegistration

        opts = {"queue": queue, "connection": connection, "tries": tries, "backoff": backoff}
        opts["timeout"] = timeout
        if not queued and any(v is not None for v in opts.values()):
            label = getattr(event_type, "__qualname__", event_type)
            set_opts = "/".join(k for k, v in opts.items() if v is not None)
            msg = f"Listener for {label!r} sets {set_opts} but not queued=True."
            self.problems.append(ValueError(msg))
        after = queued if after_commit is None else after_commit
        reg = ListenerRegistration(event_type, handler, after, queued, name=name or "", **opts)
        self.listener_items.append(reg)

    def jobs(self, *items: Any) -> None:
        self.job_items.extend(items)

    def ticks(self, *items: Any) -> None:
        self.tick_items.extend(items)

    def schedule(self, fn: Callable[..., Any]) -> None:
        self.schedule_hooks.append(fn)

    def queue_connection(
        self,
        name: str,
        driver: Any = "redis",
        *,
        redis: str = "default",
        prefix: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Register an extra named queue connection.

        Pass a ready ``Driver`` instance, or declare a Redis one by connection name:
        ``r.queue_connection("audit", driver="redis", redis="default", prefix="aud:")``. The
        declarative form uses the App's pooled ``app.redis`` (closed on shutdown); ``prefix``
        defaults to ``QUEUE_PREFIX``.
        """
        if isinstance(driver, str):
            from karu.queue.connections import declare_redis

            driver = declare_redis(self.problems, name, driver, redis, prefix, retry_after)
            if driver is None:
                return
        self.queue_connection_items[name] = driver

    def query_listeners(self, *listeners: Any) -> None:
        self.query_listener_items.extend(listeners)

    def log_handler(self, fn: LogHandler) -> None:
        self.log_handlers.append(fn)

    def errors(self, err_cfg: Errors) -> None:
        self.error_configs.append(err_cfg)

    def views(self, ns: str, path: str | Path) -> None:
        from karu.view.engine import validate_namespace

        try:
            valid_ns = validate_namespace(ns)
        except ValueError as exc:
            self.problems.append(exc)
            return
        self.view_namespaces[valid_ns] = Path(path)

    def vendor_assets(self, ns: str, path: str | Path) -> None:
        from karu.view.engine import validate_namespace

        try:
            valid_ns = validate_namespace(ns)
        except ValueError as exc:
            self.problems.append(exc)
            return
        self.vendor_asset_dirs[valid_ns] = Path(path)

    def disk(self, name: str, disk: Any) -> None:
        if not name or not name.strip():
            self.problems.append(ValueError("Disk name must be a non-empty string."))
            return
        self.disk_items[name] = disk

    def mailer(self, name: str, transport: Any) -> None:
        if not name or not name.strip():
            self.problems.append(ValueError("Mailer name must be a non-empty string."))
            return
        self.mailer_items[name] = transport

    def sms_driver(self, driver: Any) -> None:
        """Register an SMS driver on this App's SmsManager."""
        if driver is None:
            self.problems.append(ValueError("sms_driver() requires a non-None driver instance."))
            return
        self.sms_driver_item = driver

    def slack_driver(self, driver: Any) -> None:
        """Register a Slack driver on this App's SlackManager."""
        if driver is None:
            self.problems.append(ValueError("slack_driver() requires a non-None driver instance."))
            return
        self.slack_driver_item = driver

    def notification_channel(self, name: str, channel: Any) -> None:
        """Register a custom notification channel on this App's NotificationManager."""
        if not name or not name.strip():
            self.problems.append(
                ValueError("Notification channel name must be a non-empty string.")
            )
            return
        self.notification_channel_items[name.strip()] = channel

    def searchable(self, *models: type[Any]) -> None:
        """Register one or more searchable model classes on this App's SearchManager."""
        for model_cls in models:
            if not isinstance(model_cls, type):
                self.problems.append(
                    TypeError(f"searchable() expects model classes, got {model_cls!r}.")
                )
                continue
            self.searchable_items.append(model_cls)

    def workflow(self, *workflows: type[Any]) -> None:
        """Register one or more durable Workflow classes on this App's WorkflowManager."""
        from karu.workflow.types import validate_workflow_class

        for wf_cls in workflows:
            try:
                validate_workflow_class(wf_cls, context="workflow()")
            except TypeError as exc:
                self.problems.append(exc)
                continue
            self.workflow_items.append(wf_cls)

    def rate_limiter(self, name: str, fn: Callable[..., Any]) -> None:
        """Register a named rate limiter resolved by ``Throttle.named(name)`` on this App.

        ``fn(request)`` returns a ``karu.rate.Limit`` (or an awaitable of one). Names must be
        unique across the app and its packages."""
        if not name or not name.strip():
            self.problems.append(ValueError("Rate limiter name must be a non-empty string."))
            return
        if not callable(fn):
            self.problems.append(TypeError(f"Rate limiter {name!r} must be callable, got {fn!r}."))
            return
        key = name.strip()
        if key in self.rate_limiter_items:
            self.problems.append(ValueError(f"Duplicate rate limiter name {key!r}."))
            return
        self.rate_limiter_items[key] = fn

    def feature(self, name: str, resolver: Any) -> None:
        """Register a named feature flag resolver or static boolean on this App.

        Feature names must be unique across packages and application options."""
        from karu.feature.types import register_feature_definition

        register_feature_definition(self.feature_items, name, resolver, self.problems)

    def channel(self, pattern: str, fn: Callable[..., Any]) -> None:
        """Register a broadcast channel authorizer on the App hub (``app.reverb.authorize``)."""
        if not isinstance(pattern, str) or not pattern.strip() or not callable(fn):
            self.problems.append(
                ValueError(f"channel() needs a non-empty pattern and a callable, got {pattern!r}.")
            )
            return
        self.channel_items.append((pattern.strip(), fn))

    def on_startup(self, fn: Callable[[], Any]) -> None:
        """Register a sync or async hook run in registration order inside an app UnitScope.

        Hooks run during lifespan/``async with app`` startup, before ticks start and before the
        app serves traffic or workers start. A raising hook fails startup with a StartupError.
        """
        if not callable(fn):
            self.problems.append(TypeError(f"on_startup hook must be callable, got {fn!r}."))
            return
        self.startup_hooks.append(fn)

    def on_shutdown(self, fn: Callable[[], Any]) -> None:
        """Register a hook run in LIFO order inside an app UnitScope when the App stops.

        Hooks stay registered, so a start -> stop -> start -> stop cycle runs them each stop."""
        if not callable(fn):
            self.problems.append(TypeError(f"on_shutdown hook must be callable, got {fn!r}."))
            return
        self.shutdown_hooks.append(fn)


def builder[T](registrar: Registrar, cls: type[T]) -> T:
    """Return the shared registration-time builder instance for cls, creating it once.

    The instance is auto-registered as an application service after registration completes
    unless an explicit service of the exact same type was registered.
    """
    existing = registrar.builders.get(cls)
    if existing is not None:
        return existing
    instance = cls()
    registrar.builders[cls] = instance
    return instance
