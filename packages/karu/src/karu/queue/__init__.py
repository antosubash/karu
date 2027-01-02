"""Karu async queue system: JSON-only jobs, drivers, chains, batches, worker, and CLI."""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from karu._internal.scope import current_app, require_app
from karu.queue._make_job import MakeJobCommand
from karu.queue.batch_redis import RedisBatchStore
from karu.queue.chains import (
    Batch,
    BatchOutcome,
    BatchRepository,
    Chain,
    MemoryBatchStore,
    PendingBatch,
)
from karu.queue.commands import (
    QueueClearCommand,
    QueueFailedCommand,
    QueueFlushCommand,
    QueueForgetCommand,
    QueueRetryCommand,
    QueueShowCommand,
    QueueStatusCommand,
    QueueWorkCommand,
)
from karu.queue.connections import RedisQueueConnection
from karu.queue.contracts import (
    DEFAULT_UNIQUE_FOR_SECONDS,
    BulkPusher,
    Driver,
    Failer,
    Job,
    JobEnvelope,
    JobFailed,
    JobMiddleware,
    JobProcessed,
    JobProcessing,
    JobReleasedError,
    JobTimeoutError,
    QueueCounts,
    QueueError,
    Renewer,
    Sizer,
    UnknownJobError,
    escape_redis_glob,
    validate_unique_for,
)
from karu.queue.drivers_local import DiscardDriver, MemoryDriver, SyncDriver
from karu.queue.failed import FailedJob
from karu.queue.job import (
    FunctionJob,
    JobMeta,
    JobRegistry,
    job,
    job_meta,
    job_middleware_of,
    job_name_of,
    job_options_of,
)
from karu.queue.manager import QueueInterceptorFn, QueueManager
from karu.queue.middleware import RateLimited, WithoutOverlapping
from karu.queue.redis_driver import RedisDriver
from karu.queue.worker import Worker, execute_envelope

if TYPE_CHECKING:
    from karu.queue.batch_database import DatabaseBatchStore
    from karu.queue.database import DatabaseDriver, create_queue_tables, queue_migration

_LAZY_DB_EXPORTS = MappingProxyType(
    {
        "DatabaseBatchStore": ("karu.queue.batch_database", "DatabaseBatchStore"),
        "DatabaseDriver": ("karu.queue.database", "DatabaseDriver"),
        "create_queue_tables": ("karu.queue.database", "create_queue_tables"),
        "queue_migration": ("karu.queue.database", "queue_migration"),
    }
)


async def dispatch(
    job_obj: Any,
    *,
    queue: str | None = None,
    delay: float | None = None,
    connection: str | None = None,
    after_commit: bool | None = None,
) -> JobEnvelope | None:
    """Dispatch a job onto the current application's queue."""
    return await require_app("karu.queue.dispatch").queue.dispatch(
        job_obj,
        queue=queue,
        delay=delay,
        connection=connection,
        after_commit=after_commit,
    )


async def dispatch_sync(job_obj: Any, *, queue: str | None = None) -> Any:
    """Run a job immediately in the current application's queue scope."""
    return await require_app("karu.queue.dispatch_sync").queue.dispatch_sync(job_obj, queue=queue)


# Hidden from type checkers, which would read any name as ``Any``.
if not TYPE_CHECKING:

    def __getattr__(name: str) -> Any:
        target = _LAZY_DB_EXPORTS.get(name)
        if target is None:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        mod_name, attr_name = target
        import importlib

        return getattr(importlib.import_module(mod_name), attr_name)


__all__ = [
    "DEFAULT_UNIQUE_FOR_SECONDS",
    "Batch",
    "BatchOutcome",
    "BatchRepository",
    "BulkPusher",
    "Chain",
    "DatabaseBatchStore",
    "DatabaseDriver",
    "DiscardDriver",
    "Driver",
    "FailedJob",
    "Failer",
    "FunctionJob",
    "Job",
    "JobEnvelope",
    "JobFailed",
    "JobMeta",
    "JobMiddleware",
    "JobProcessed",
    "JobProcessing",
    "JobRegistry",
    "JobReleasedError",
    "JobTimeoutError",
    "MakeJobCommand",
    "MemoryBatchStore",
    "MemoryDriver",
    "PendingBatch",
    "QueueClearCommand",
    "QueueCounts",
    "QueueError",
    "QueueFailedCommand",
    "QueueFlushCommand",
    "QueueForgetCommand",
    "QueueInterceptorFn",
    "QueueManager",
    "QueueRetryCommand",
    "QueueShowCommand",
    "QueueStatusCommand",
    "QueueWorkCommand",
    "RateLimited",
    "RedisBatchStore",
    "RedisDriver",
    "RedisQueueConnection",
    "Renewer",
    "Sizer",
    "SyncDriver",
    "UnknownJobError",
    "WithoutOverlapping",
    "Worker",
    "create_queue_tables",
    "current_app",
    "dispatch",
    "dispatch_sync",
    "escape_redis_glob",
    "execute_envelope",
    "job",
    "job_meta",
    "job_middleware_of",
    "job_name_of",
    "job_options_of",
    "queue_migration",
    "require_app",
    "validate_unique_for",
]
