"""Phase 5a boot validation, lazy runtime builders, queued events, and App mixin."""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Mapping
from typing import Any

from karu._boot import invoke_hook
from karu._boot_queue_checks import validate_redis_queue_connections, validate_unique_jobs
from karu.event.queued import (
    BUILTIN_QUEUE_CONNECTIONS,
    QueuedEventJob,
    validate_queued_listeners,
    wire_queued_events,
)

_logger = logging.getLogger("karu.runtime")
_BUILTIN_QUEUE_DRIVERS = BUILTIN_QUEUE_CONNECTIONS
_QUEUE_PREFIX_RE = re.compile(r"[A-Za-z0-9_.:{}\-]{1,64}")

__all__ = [
    "Phase5AppMixin",
    "build_queue_manager",
    "build_schedule",
    "build_workflows",
    "init_phase5_state",
    "shutdown_phase5",
    "start_phase5",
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
    """Validate QUEUE_DRIVER and required Redis configuration loudly at boot."""
    from karu.date._tz import resolve_timezone

    try:
        resolve_timezone(str(cfg.app.timezone))
    except ValueError as exc:
        errors.append(ValueError(f"APP_TIMEZONE is invalid: {exc}"))
    prefix = str(cfg.queue.prefix)
    if not _QUEUE_PREFIX_RE.fullmatch(prefix):
        errors.append(
            ValueError(
                f"QUEUE_PREFIX {prefix!r} is invalid: use 1-64 characters from "
                "letters, digits and _ - . : { } (e.g. 'myapp_q:')."
            )
        )
    validate_redis_queue_connections(opts, cfg, queue_connections, errors)
    validate_unique_jobs(opts, cfg, jobs, queue_connections, errors)
    driver = str(cfg.queue.driver).strip().lower()
    if driver not in _BUILTIN_QUEUE_DRIVERS and driver not in queue_connections:
        errors.append(ValueError(f"Unsupported QUEUE_DRIVER: {driver!r}."))
        return
    if driver == "redis" and "redis" not in queue_connections:
        has_redis_url = bool(cfg.redis.url.get_secret_value().strip())
        redis_urls = opts.redis_urls or {}
        has_named = "queue" in redis_urls or "default" in redis_urls
        if not (has_redis_url or has_named):
            errors.append(
                ValueError(
                    "QUEUE_DRIVER is 'redis' but no Redis connection is configured "
                    "(set REDIS_URL or pass options.redis_urls or options.queue_connections)."
                )
            )
    elif driver == "sqs" and "sqs" not in queue_connections:
        _validate_sqs_queue_config(cfg.queue, errors)


def _validate_sqs_queue_config(qcfg: Any, errors: list[Exception]) -> None:
    if (
        not qcfg.sqs_access_key_id.strip()
        or not qcfg.sqs_secret_access_key.get_secret_value().strip()
    ):
        errors.append(
            ValueError(
                "QUEUE_DRIVER is 'sqs' but SQS_ACCESS_KEY_ID / SQS_SECRET_ACCESS_KEY "
                "(or AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY) are not configured."
            )
        )
    from karu.queue.sqs import SQSDriver

    try:
        SQSDriver(
            region=qcfg.sqs_region,
            access_key_id=qcfg.sqs_access_key_id,
            secret_access_key=qcfg.sqs_secret_access_key,
            queue_url=qcfg.sqs_queue_url.strip() or None,
            queue_prefix=qcfg.sqs_queue_prefix.strip() or None,
            session_token=qcfg.sqs_session_token.get_secret_value().strip() or None,
            endpoint_url=qcfg.sqs_endpoint.strip() or None,
            wait_time_seconds=qcfg.sqs_wait_time_seconds,
            visibility_timeout=qcfg.sqs_visibility_timeout,
        )
    except ValueError as exc:
        errors.append(exc)


def init_phase5_state(
    app: Any,
    registrar: Any,
    jobs: tuple[Any, ...],
    ticks: tuple[Any, ...],
    queue_connections: Mapping[str, Any],
) -> None:
    """Attach Phase 5a lazy runtime state and queued event hook onto App."""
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


def build_queue_manager(app: Any) -> Any:
    """Build the per-App QueueManager with allowlisted jobs and configured drivers."""
    from karu._boot_runtime import AppClockProxy
    from karu.broadcast.job import BroadcastJob
    from karu.queue.drivers_local import DiscardDriver, MemoryDriver, SyncDriver
    from karu.queue.job import JobRegistry
    from karu.queue.manager import QueueManager
    from karu.workflow.manager import RunWorkflowJob

    driver_name = str(app.config.queue.driver).strip().lower()
    retry_after = float(app.config.queue.retry_after)
    clock_proxy = AppClockProxy(app)

    registry = JobRegistry()
    for item in app._jobs:
        registry.register(item)
    registry.register(QueuedEventJob)
    registry.register(BroadcastJob)
    registry.register(RunWorkflowJob)

    from karu.queue.connections import resolve_queue_connections

    drivers: dict[str, Any] = resolve_queue_connections(app, app._queue_connections, clock_proxy)
    drivers.setdefault("discard", DiscardDriver())
    drivers.setdefault("memory", MemoryDriver(retry_after=retry_after, clock=clock_proxy))

    manager = QueueManager(
        drivers,
        default=driver_name,
        registry=registry,
        cache=app.cache,
        events=app.events,
        clock=clock_proxy,
        app=app,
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

        names = app.redis.names()
        conn_name = "queue" if "queue" in names else "default"
        if conn_name not in names:
            raise ValueError(
                "QUEUE_DRIVER is 'redis' but no Redis connection is configured "
                "(set REDIS_URL or pass options.redis_urls or options.queue_connections)."
            )
        manager.register_driver(
            "redis",
            RedisDriver(
                app.redis.from_(conn_name),
                prefix=str(app.config.queue.prefix),
                retry_after=retry_after,
                clock=clock_proxy,
            ),
        )
    elif driver_name == "sqs" and "sqs" not in drivers:
        from karu.queue.sqs import SQSDriver

        qcfg = app.config.queue
        manager.register_driver(
            "sqs",
            SQSDriver(
                region=qcfg.sqs_region,
                access_key_id=qcfg.sqs_access_key_id,
                secret_access_key=qcfg.sqs_secret_access_key,
                queue_url=qcfg.sqs_queue_url.strip() or None,
                queue_prefix=qcfg.sqs_queue_prefix.strip() or None,
                session_token=qcfg.sqs_session_token.get_secret_value().strip() or None,
                endpoint_url=qcfg.sqs_endpoint.strip() or None,
                wait_time_seconds=qcfg.sqs_wait_time_seconds,
                visibility_timeout=qcfg.sqs_visibility_timeout,
                clock=clock_proxy,
            ),
        )
    elif driver_name not in _BUILTIN_QUEUE_DRIVERS and driver_name not in drivers:
        raise ValueError(f"Unsupported QUEUE_DRIVER: {driver_name!r}.")
    if driver_name == "redis":
        _attach_redis_batches(manager, clock_proxy)

    return manager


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
        invoke_hook(hook, sched, app.config)
    return sched


def build_workflows(app: Any) -> Any:
    """Create the per-App WorkflowManager lazily from Options, WorkflowConfig, and registrations."""
    from karu._boot_runtime import AppClockProxy
    from karu._boot_v020 import build_workflow_store
    from karu.workflow.manager import WorkflowManager

    return WorkflowManager(
        store=build_workflow_store(app),
        workflows=app._workflow_classes,
        queue_resolver=lambda: app.queue,
        clock=AppClockProxy(app),
        default_queue=app.config.workflow.queue.strip() or "default",
        app=app,
    )


def start_phase5(app: Any, process: str | None = None) -> None:
    """Start the per-App TickRunner for the ticks placed in ``process`` (all when ``None``)."""
    ticks = tuple(t for t in app._ticks if t.runs_in(process))
    if not ticks:
        return
    from karu.task.ticks import TickRunner

    if app._tick_runner is None:
        app._tick_runner = TickRunner(app, ticks)
    app._tick_runner.start()


async def shutdown_phase5(app: Any) -> None:
    """Stop any running TickRunner cleanly and release Phase 5 references."""
    runner = getattr(app, "_tick_runner", None)
    if runner is not None:
        app._tick_runner = None
        try:
            await runner.stop()
        except Exception:
            _logger.exception("Error stopping TickRunner during shutdown.")
    with contextlib.suppress(Exception):
        app._queue = None
    with contextlib.suppress(Exception):
        app._workflows = None


class Phase5AppMixin:
    """Lazy Phase 5 runtime properties and tick lifecycle hooks mixed into App."""

    _queue: Any
    _schedule: Any
    _tick_runner: Any
    _workflows: Any

    @property
    def queue(self) -> Any:
        if self._queue is None:
            self._queue = build_queue_manager(self)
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
        start_phase5(self, process)

    async def run_tick(self, name: str) -> None:
        """Run the named tick once inside an app scope, propagating its exceptions (tests)."""
        from karu._boot_lifecycle import run_tick

        await run_tick(self, name)

    async def stop_ticks(self) -> None:
        await shutdown_phase5(self)
