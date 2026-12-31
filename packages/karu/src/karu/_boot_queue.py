"""Boot checks, lazy builders and App mixin for the queue, schedule, ticks and workflows."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from karu._boot_queue_checks import validate_cache_backed_jobs, validate_redis_queue_connections
from karu._internal.callables import call_with_accepted, resolve_option_or_factory
from karu._internal.choices import one_of
from karu._internal.clock import AppClockProxy
from karu._internal.redis_config import check_connection, connection_for
from karu.event.queued import (
    QueuedEventJob,
    validate_queued_listeners,
    wire_queued_events,
)
from karu.queue.connections import (
    BUILTIN_QUEUE_CONNECTIONS,
    QUEUE_PREFIX_RE,
    resolve_queue_connections,
)

_BUILTIN_WORKFLOW_STORES = frozenset({"memory", "database"})
_logger = logging.getLogger("karu.runtime")

__all__ = [
    "QueueAppMixin",
    "build_queue_manager",
    "build_schedule",
    "build_workflows",
    "init_queue_state",
    "shutdown_queue",
    "start_ticks",
    "validate_queue_config",
    "validate_queued_listeners",
    "wire_queued_events",
]


def validate_queue_config(
    opts: Any,
    cfg: Any,
    queue_connections: Mapping[str, Any],
    errors: list[Exception],
    jobs: tuple[Any, ...] = (),
) -> None:
    """Validate the queue, time zone and WORKFLOW_STORE settings loudly at boot."""
    from karu.dates._tz import resolve_timezone

    try:
        resolve_timezone(str(cfg.app.timezone))
    except ValueError as exc:
        errors.append(ValueError(f"APP_TIMEZONE is invalid: {exc}"))
    for name, seconds in (
        ("QUEUE_TIMEOUT", cfg.queue.timeout),
        ("QUEUE_RETRY_AFTER", cfg.queue.retry_after),
    ):
        if seconds <= 0:
            errors.append(ValueError(f"{name} must be more than 0 seconds, got {seconds!r}."))
    prefix = str(cfg.queue.prefix)
    if not QUEUE_PREFIX_RE.fullmatch(prefix):
        errors.append(
            ValueError(
                f"QUEUE_PREFIX {prefix!r} is invalid: use 1-64 characters from "
                "letters, digits and _ - . : { } (e.g. 'myapp_q:')."
            )
        )
    if opts.workflow_store is None and cfg.workflow.store not in _BUILTIN_WORKFLOW_STORES:
        errors.append(
            ValueError(
                f"Unsupported WORKFLOW_STORE: {cfg.workflow.store!r}. "
                f"Use one of: {one_of(_BUILTIN_WORKFLOW_STORES)}."
            )
        )
    validate_redis_queue_connections(opts, cfg, queue_connections, errors)
    validate_cache_backed_jobs(opts, cfg, jobs, queue_connections, errors)
    if cache_store := str(cfg.queue.cache_store).strip():
        raw_stores = opts.cache_stores
        if raw_stores is None or (isinstance(raw_stores, Mapping) and not raw_stores):
            if cache_store != "default":
                errors.append(
                    ValueError(
                        f"Unknown QUEUE_CACHE_STORE {cache_store!r}: no named cache stores are "
                        "configured (only 'default' is available)."
                    )
                )
        elif isinstance(raw_stores, Mapping) and cache_store not in raw_stores:
            errors.append(
                ValueError(
                    f"Unknown QUEUE_CACHE_STORE {cache_store!r}. "
                    f"Use one of: {one_of(set(raw_stores))}."
                )
            )
    driver = cfg.queue.driver
    if driver not in BUILTIN_QUEUE_CONNECTIONS and driver not in queue_connections:
        errors.append(
            ValueError(
                f"Unsupported QUEUE_DRIVER: {driver!r}. "
                f"Use one of: {one_of(BUILTIN_QUEUE_CONNECTIONS | set(queue_connections))}."
            )
        )
        return
    if driver == "redis" and "redis" not in queue_connections:
        check_connection("queue", opts, cfg, errors)


def init_queue_state(
    app: Any,
    registrar: Any,
    jobs: tuple[Any, ...],
    ticks: tuple[Any, ...],
    queue_connections: Mapping[str, Any],
) -> None:
    """Attach the lazy queue, schedule and workflow state, and queued events, onto App."""
    sched_hooks = list(registrar.schedule_hooks)
    if app.options.schedule is not None:
        sched_hooks.append(app.options.schedule)
    workflow_classes: list[type[Any]] = list(registrar.workflow_items)
    if app.options.workflows:
        workflow_classes.extend(app.options.workflows)
    app._jobs = jobs
    app._ticks = ticks
    app._schedule_hooks = tuple(sched_hooks)
    app._queue_connections = dict(queue_connections)
    app._workflow_classes = tuple(workflow_classes)
    app._queue = None
    app._schedule = None
    app._tick_runner = None
    app._workflows = None
    wire_queued_events(app)


def register_framework_jobs(registry: Any) -> None:
    """Register allowlisted JSON mail, notification, and search sync jobs once."""
    from karu.mail.manager import SendMailJob
    from karu.notification.manager import SendNotificationJob
    from karu.search.sync import SearchResyncJob, SearchSyncJob

    for job_cls in (SendMailJob, SendNotificationJob, SearchSyncJob, SearchResyncJob):
        if not registry.is_registered(job_cls.__karu_job_name__):
            registry.register(job_cls)


def build_queue_manager(app: Any) -> Any:
    """Build the per-App QueueManager with allowlisted jobs and configured drivers."""
    from karu.broadcast.job import BroadcastJob
    from karu.queue.drivers_local import DiscardDriver, MemoryDriver, SyncDriver
    from karu.queue.job import JobRegistry
    from karu.queue.manager import QueueManager
    from karu.workflow.manager import RunWorkflowJob

    driver_name = app.config.queue.driver
    retry_after = float(app.config.queue.retry_after)
    clock_proxy = AppClockProxy(app)

    registry = JobRegistry()
    for item in app._jobs:
        registry.register(item)
    registry.register(QueuedEventJob)
    registry.register(BroadcastJob)
    registry.register(RunWorkflowJob)

    drivers: dict[str, Any] = resolve_queue_connections(app, app._queue_connections, clock_proxy)
    drivers.setdefault("discard", DiscardDriver())
    drivers.setdefault("memory", MemoryDriver(retry_after=retry_after, clock=clock_proxy))

    store_name = str(app.config.queue.cache_store).strip()
    queue_cache = app.cache.use(store_name) if store_name else app.cache

    manager = QueueManager(
        drivers,
        default=driver_name,
        registry=registry,
        cache=queue_cache,
        events=app.events,
        clock=clock_proxy,
        app=app,
        default_queue=_default_queue(app),
        default_timeout=float(app.config.queue.timeout),
    )
    if "sync" not in drivers:
        manager.register_driver("sync", SyncDriver(manager))

    if driver_name == "database":
        from karu.queue.batch_database import DatabaseBatchStore

        if "database" not in drivers:
            from karu.queue.database import DatabaseDriver

            manager.register_driver(
                "database",
                DatabaseDriver(app.db, retry_after=retry_after, clock=clock_proxy),
            )
        manager.batches = DatabaseBatchStore(app.db, clock=clock_proxy)
    elif driver_name == "redis" and "redis" not in drivers:
        from karu.queue.redis_driver import RedisDriver

        conn_name = connection_for("queue", app.redis.names())
        manager.register_driver(
            "redis",
            RedisDriver(
                app.redis.from_(conn_name),
                prefix=str(app.config.queue.prefix),
                retry_after=retry_after,
                clock=clock_proxy,
            ),
        )
    elif driver_name not in BUILTIN_QUEUE_CONNECTIONS and driver_name not in drivers:
        raise ValueError(f"Unsupported QUEUE_DRIVER: {driver_name!r}.")
    if driver_name == "redis":
        _attach_redis_batches(manager, clock_proxy)

    return manager


def _default_queue(app: Any) -> str:
    return app.config.queue.default_queue.strip() or "default"


def _attach_redis_batches(manager: Any, clock: Any) -> None:
    """Use a shared RedisBatchStore (same client/prefix as the queue) for QUEUE_DRIVER=redis."""
    from karu.queue.batch_redis import RedisBatchStore

    drv = manager.use("redis")
    client = getattr(drv, "client", None)
    if client is not None:
        prefix = str(getattr(drv, "prefix", "karu_q:"))
        manager.batches = RedisBatchStore(client, prefix=prefix, clock=clock)


def build_schedule(app: Any) -> Any:
    """Create a fresh Schedule populated by package and app schedule hooks."""
    from karu.schedule.schedule import Schedule

    sched = Schedule(timezone=app.config.app.timezone)
    for hook in app._schedule_hooks:
        call_with_accepted(hook, sched, app.config)
    return sched


def build_workflow_store(app: Any) -> Any:
    """Resolve the WorkflowStore from Options.workflow_store or WorkflowConfig."""
    opt = app.options.workflow_store
    if opt is not None:
        return resolve_option_or_factory(opt, app)
    if app.config.workflow.store == "database":
        from karu.workflow.store_db import DatabaseWorkflowStore

        return DatabaseWorkflowStore(app, clock=AppClockProxy(app))
    return None


def build_workflows(app: Any) -> Any:
    """Create the per-App WorkflowManager lazily from Options, WorkflowConfig, and registrations."""
    from karu.workflow.manager import WorkflowManager

    return WorkflowManager(
        store=build_workflow_store(app),
        workflows=app._workflow_classes,
        queue_resolver=lambda: app.queue,
        clock=AppClockProxy(app),
        default_queue=app.config.workflow.queue.strip() or _default_queue(app),
        app=app,
    )


def start_ticks(app: Any, process: str | None = None) -> None:
    """Start the per-App TickRunner for the ticks placed in ``process`` (all when ``None``)."""
    ticks = tuple(t for t in app._ticks if t.runs_in(process))
    if not ticks:
        return
    from karu.task.ticks import TickRunner

    if app._tick_runner is None:
        app._tick_runner = TickRunner(app, ticks)
    app._tick_runner.start()


async def shutdown_queue(app: Any) -> None:
    """Stop the running ticks and drop the queue and workflow managers."""
    runner = getattr(app, "_tick_runner", None)
    if runner is not None:
        app._tick_runner = None
        try:
            await runner.stop()
        except Exception:
            _logger.exception("Error stopping TickRunner during shutdown.")
    app._queue = app._workflows = None


class QueueAppMixin:
    """Lazy ``app.queue``, ``app.schedule`` and ``app.workflows``, and the tick loops."""

    _queue: Any
    _schedule: Any
    _tick_runner: Any
    _workflows: Any

    @property
    def queue(self) -> Any:
        if self._queue is None:
            self._queue = build_queue_manager(self)
        register_framework_jobs(self._queue.registry)  # also when a test replaced the manager
        return self._queue

    @property
    def schedule(self) -> Any:
        if self._schedule is None:
            self._schedule = build_schedule(self)
        return self._schedule

    @property
    def workflows(self) -> Any:
        if self._workflows is None:
            self._workflows = build_workflows(self)
        return self._workflows

    def swap_workflows(self, manager: Any) -> Any:
        """Replace this App's WorkflowManager and return the previous one."""
        previous = self.workflows
        self._workflows = manager
        return previous

    @property
    def ticks(self) -> tuple[Any, ...]:
        """Registered :class:`~karu.task.ticks.Tick` definitions (options + packages), read-only."""
        return tuple(getattr(self, "_ticks", ()))

    def start_ticks(self, process: str | None = None) -> None:
        """Start the in-process tick loops (idempotent). Called by serve/lifespan and by
        long-running commands that declare ``with_ticks = True``; never by one-off commands.

        ``process`` is the kind of process starting them (``"serve"``, ``"queue"``,
        ``"schedule"``, ...); only ticks placed there (``Tick.processes``) start. ``None`` starts
        every tick."""
        start_ticks(self, process)

    async def run_tick(self, name: str) -> None:
        """Run the named tick once inside an app scope, propagating its exceptions (tests)."""
        from karu._boot_lifecycle import run_tick

        await run_tick(self, name)

    async def stop_ticks(self) -> None:
        await shutdown_queue(self)
