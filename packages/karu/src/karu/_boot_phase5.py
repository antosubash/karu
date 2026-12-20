"""Phase 5a boot validation, lazy runtime builders, queued events, and App mixin."""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, get_type_hints

from karu._boot import invoke_hook
from karu._internal.json import decode_json, encode_json
from karu._internal.scope import require_app
from karu.event.dispatcher import queued_listener_name as _queued_listener_name
from karu.queue.contracts import UnknownJobError

_logger = logging.getLogger("karu.runtime")
_BUILTIN_QUEUE_DRIVERS = frozenset({"sync", "database", "redis", "discard", "memory"})

__all__ = [
    "Phase5AppMixin",
    "build_queue_manager",
    "build_schedule",
    "init_phase5_state",
    "shutdown_phase5",
    "start_phase5",
    "validate_queue_config",
    "wire_queued_events",
]


def validate_queue_config(
    opts: Any,
    cfg: Any,
    queue_connections: Mapping[str, Any],
    errors: list[Exception],
) -> None:
    """Validate QUEUE_DRIVER and required Redis configuration loudly at boot."""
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


def _serialize_event(event: Any) -> dict[str, Any]:
    if hasattr(event, "to_payload") and callable(event.to_payload):
        raw: Any = event.to_payload()
    elif dataclasses.is_dataclass(event) and not isinstance(event, type):
        raw = {f.name: getattr(event, f.name) for f in dataclasses.fields(event)}
    elif hasattr(event, "model_dump") and callable(event.model_dump):
        raw = event.model_dump(mode="json")
    elif isinstance(event, Mapping):
        raw = dict(event)
    elif hasattr(event, "__dict__"):
        raw = {k: v for k, v in vars(event).items() if not k.startswith("_") and not callable(v)}
    else:
        raise TypeError(f"Cannot JSON-serialize queued event of type {type(event).__qualname__}.")
    decoded = decode_json(encode_json(dict(raw)))
    if not isinstance(decoded, dict):
        raise ValueError("Queued event payload must serialize to a JSON object.")
    return decoded


def _deserialize_event(event_type: type[Any], data: Mapping[str, Any]) -> Any:
    from karu.queue._job_serde import coerce_value as _coerce_value

    if hasattr(event_type, "from_payload") and callable(event_type.from_payload):
        return event_type.from_payload(dict(data))
    if hasattr(event_type, "model_validate") and callable(event_type.model_validate):
        return event_type.model_validate(dict(data))
    if event_type is dict:
        return dict(data)
    if dataclasses.is_dataclass(event_type):
        try:
            hints = get_type_hints(event_type)
        except Exception:
            hints = {}
        kwargs: dict[str, Any] = {}
        for field in dataclasses.fields(event_type):
            if field.name in data:
                kwargs[field.name] = _coerce_value(data[field.name], hints.get(field.name))
        return event_type(**kwargs)
    return event_type(**dict(data))


@dataclass(slots=True)
class _QueuedEventJob:
    """Allowlisted JSON-only job wrapper dispatching registered queued event listeners."""

    __karu_job_name__ = "karu.event.queued_listener"
    queue = "default"
    tries = 3
    backoff = (1.0, 5.0, 30.0)
    timeout = 60.0
    after_commit = True

    listener_name: str
    event_data: dict[str, Any]

    async def handle(self) -> None:
        app = require_app("karu.event.queued_listener")
        matched = next(
            (
                reg
                for reg in app.events.registrations()
                if reg.queued and _queued_listener_name(reg) == self.listener_name
            ),
            None,
        )
        if matched is None:
            raise UnknownJobError(
                f"Unknown queued event listener {self.listener_name!r}; refusing to execute."
            )
        event_obj = _deserialize_event(matched.event_type, self.event_data)
        result = matched.handler(event_obj)
        if inspect.isawaitable(result):
            await result


def wire_queued_events(app: Any) -> None:
    """Bind app.events.queue_dispatch to enqueue allowlisted JSON event listener jobs."""

    async def _dispatch_queued(reg: Any, event: Any) -> Any:
        listener_name = _queued_listener_name(reg)
        payload = _serialize_event(event)
        job_obj = _QueuedEventJob(listener_name=listener_name, event_data=payload)
        return await app.queue.dispatch(job_obj, queue=reg.queue, after_commit=False)

    app.events.set_queue_dispatch(_dispatch_queued)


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
    app._jobs = jobs
    app._ticks = ticks
    app._schedule_hooks = tuple(sched_hooks)
    app._queue_connections = dict(queue_connections)
    app._queue = None
    app._schedule = None
    app._tick_runner = None
    wire_queued_events(app)


def build_queue_manager(app: Any) -> Any:
    """Build the per-App QueueManager with allowlisted jobs and configured drivers."""
    from karu._boot_runtime import AppClockProxy
    from karu.queue.drivers_local import DiscardDriver, MemoryDriver, SyncDriver
    from karu.queue.job import JobRegistry
    from karu.queue.manager import QueueManager

    driver_name = str(app.config.queue.driver).strip().lower()
    retry_after = float(app.config.queue.retry_after)
    clock_proxy = AppClockProxy(app)

    registry = JobRegistry()
    for item in app._jobs:
        registry.register(item)
    registry.register(_QueuedEventJob)

    drivers: dict[str, Any] = dict(app._queue_connections)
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
            RedisDriver(app.redis.from_(conn_name), retry_after=retry_after, clock=clock_proxy),
        )
    elif driver_name not in _BUILTIN_QUEUE_DRIVERS and driver_name not in drivers:
        raise ValueError(f"Unsupported QUEUE_DRIVER: {driver_name!r}.")

    return manager


def build_schedule(app: Any) -> Any:
    """Create a fresh Schedule populated by package and app schedule hooks."""
    from karu.schedule.schedule import Schedule

    sched = Schedule()
    for hook in app._schedule_hooks:
        invoke_hook(hook, sched, app.config)
    return sched


def start_phase5(app: Any) -> None:
    """Start the per-App TickRunner only when periodic ticks are registered."""
    if not app._ticks:
        return
    from karu.task.ticks import TickRunner

    if app._tick_runner is None:
        app._tick_runner = TickRunner(app, app._ticks)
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


class Phase5AppMixin:
    """Lazy Phase 5 runtime properties and tick lifecycle hooks mixed into App."""

    _queue: Any
    _schedule: Any
    _tick_runner: Any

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

    def start_ticks(self) -> None:
        """Start the in-process tick loops (idempotent). Called by serve/lifespan and by
        long-running commands that declare ``with_ticks = True``; never by one-off commands."""
        start_phase5(self)

    async def run_tick(self, name: str) -> None:
        """Run the named tick once inside an app scope, propagating its exceptions (tests)."""
        from karu._boot_lifecycle import run_tick

        await run_tick(self, name)

    async def stop_ticks(self) -> None:
        await shutdown_phase5(self)
