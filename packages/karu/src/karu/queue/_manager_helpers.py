"""Helper functions for QueueManager envelope building, unique locks, and shared guards."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu._internal.scope import chosen_locale, get_hidden_log_attrs, get_log_attrs
from karu.cache.stores_local import MemoryStore
from karu.queue._debounce import debounce_key_for
from karu.queue.chains import MemoryBatchStore
from karu.queue.contracts import (
    UNREADABLE_JOB,
    BulkPusher,
    Failer,
    JobEnvelope,
    QueueError,
    job_cache_key,
    now_ts,
)
from karu.queue.job import JobRegistry, job_options_of
from karu.tracing.context import active_traceparent, active_tracer, resolve_app_tracer

__all__ = [
    "acquire_unique",
    "assert_shared_batch_store",
    "assert_shared_cache",
    "build_envelope",
    "envelope_to_row",
    "is_memory_cache",
    "is_shared_driver",
    "push_many",
    "push_unique",
    "queue_span_attrs",
    "queue_tracer",
    "release_unique",
    "retry_failed_impl",
    "unique_key_for",
]


_RETRY_CLAIM = 60.0


def is_shared_driver(driver: Any) -> bool:
    """Return True if driver coordinates work across multiple processes/workers."""
    return bool(getattr(driver, "is_shared", False))


def is_memory_cache(cache: Any) -> bool:
    """Return True if cache is backed by a process-local MemoryStore."""
    if cache is None:
        return False
    try:
        repo = cache.use() if hasattr(cache, "use") else cache
        store = getattr(repo, "store", repo)
        return isinstance(store, MemoryStore)
    except Exception:
        return False


def assert_shared_batch_store(driver: Any, batches: Any) -> None:
    """Reject process-local MemoryBatchStore when dispatching batches on a shared queue."""
    if is_shared_driver(driver) and isinstance(batches, MemoryBatchStore):
        raise QueueError("Job batches on shared queues require a shared BatchRepository.")


def unique_key_for(job_obj: Any, job_name: str, payload: dict[str, Any]) -> str:
    """Return the lock key of a unique job, from its ``unique_id`` or else its payload."""
    custom = getattr(job_obj, "unique_id", None)
    if callable(custom):
        custom = str(custom())
    # The job's name is part of the key, so two kinds of job may use the same ID.
    own_id = custom if isinstance(custom, str) and custom else payload
    return job_cache_key("unique", job_name, own_id)


def build_envelope(
    registry: JobRegistry,
    job_obj: Any,
    *,
    clock: Clock | None = None,
    queue: str | None = None,
    delay: float | None = None,
    chain: tuple[dict[str, Any], ...] = (),
    chain_id: str | None = None,
    batch_id: str | None = None,
    default_queue: str = "default",
    default_timeout: float = 60.0,
) -> tuple[JobEnvelope, bool]:
    """Serialize job via allowlist; return its envelope and its ``after_commit`` option."""
    job_name, payload = registry.serialize(job_obj)
    opts = job_options_of(job_obj)
    now = now_ts(clock)
    delay_sec = max(0.0, float(delay)) if delay is not None else 0.0
    # A chain or batch waits for each of its jobs, so none of them may be dropped.
    debounced = opts["debounce_for"] is not None and chain_id is None and batch_id is None
    if debounced:
        delay_sec = max(delay_sec, opts["debounce_for"])
    request_id = dict(get_log_attrs()).get("request_id")
    env = JobEnvelope(
        id=uuid.uuid4().hex,
        job_name=job_name,
        payload=payload,
        queue=queue or opts["queue"] or default_queue,
        attempts=0,
        max_tries=opts["tries"],
        backoff=opts["backoff"],
        timeout=default_timeout if opts["timeout"] is None else opts["timeout"],
        available_at=now + delay_sec,
        created_at=now,
        unique_key=unique_key_for(job_obj, job_name, payload) if opts["unique"] else None,
        unique_for=opts["unique_for"],
        chain=chain,
        chain_id=chain_id,
        batch_id=batch_id,
        hidden_log_attrs=get_hidden_log_attrs(),
        debounce_key=debounce_key_for(job_obj, job_name) if debounced else None,
        locale=chosen_locale(),
        traceparent=active_traceparent(),
        request_id=None if request_id is None else str(request_id),
    )
    return env, opts["after_commit"]


def assert_shared_cache(
    cache: Any, driver: Any, feature: str, *, allow_local_cache: bool = False
) -> None:
    """Reject a missing cache, and a process-local one when the queue is shared."""
    if cache is None:
        raise QueueError(f"{feature} require a cache store on QueueManager.")
    if (
        driver is not None
        and is_shared_driver(driver)
        and not allow_local_cache
        and is_memory_cache(cache)
    ):
        raise QueueError(f"{feature} on shared queues require a shared cache store.")


async def acquire_unique(
    cache: Any,
    envelope: JobEnvelope,
    *,
    driver: Any = None,
    allow_local_cache: bool = False,
) -> JobEnvelope | None:
    """Acquire bounded unique-job lock and return updated envelope with owner token."""
    if envelope.unique_key is None:
        return envelope
    assert_shared_cache(cache, driver, "Unique jobs", allow_local_cache=allow_local_cache)
    lock = cache.lock(envelope.unique_key, seconds=envelope.unique_for)
    if not await lock.acquire():
        return None
    return replace(envelope, unique_owner=lock.owner)


async def release_unique(cache: Any, envelope: JobEnvelope) -> None:
    """Release owner-checked unique-job lock if present."""
    if envelope.unique_key is None or envelope.unique_owner is None or cache is None:
        return
    lock = cache.restore_lock(envelope.unique_key, envelope.unique_owner)
    await lock.release()


async def push_unique(
    manager: Any,
    envelope: JobEnvelope,
    push: Callable[[JobEnvelope], Awaitable[Any]],
    *,
    driver: Any,
) -> JobEnvelope | None:
    """Push ``envelope`` holding its unique lock, if it has one; None when the lock is taken."""
    locked: JobEnvelope | None = await manager.acquire_unique_lock(envelope, driver=driver)
    if locked is None:
        return None
    try:
        await push(locked)
    except BaseException:
        await manager.release_unique_lock(locked)
        raise
    return locked


def envelope_to_row(envelope: JobEnvelope, now: float) -> tuple[JobEnvelope, dict[str, Any]]:
    """Normalize timestamps and produce a database row dict for the jobs table."""
    available_at = envelope.available_at if envelope.available_at > 0 else now
    created_at = envelope.created_at if envelope.created_at > 0 else now
    stored = replace(envelope, available_at=available_at, created_at=created_at)
    return stored, {
        "queue": stored.queue,
        "payload": stored.to_json(),
        "attempts": stored.attempts,
        "reserved_at": None,
        "available_at": available_at,
        "created_at": created_at,
    }


def queue_tracer(manager: Any) -> Any:
    if manager.app is not None:
        return resolve_app_tracer(manager.app)
    return active_tracer()


def queue_span_attrs(envelope: JobEnvelope) -> dict[str, Any]:
    return {
        "messaging.system": "karu",
        "messaging.destination.name": envelope.queue,
        "messaging.message.id": envelope.id,
        "karu.job.name": envelope.job_name,
    }


async def push_many(driver: Any, envelopes: list[JobEnvelope]) -> None:
    if len(envelopes) > 1 and isinstance(driver, BulkPusher):
        await driver.bulk(envelopes)
    else:
        for env in envelopes:
            await driver.push(env)


async def retry_failed_impl(
    manager: Any, fail_uuid: str, *, connection: str | None = None
) -> JobEnvelope:
    drv = manager.use(connection)
    if not isinstance(drv, Failer):
        raise QueueError(
            f"Connection {connection or manager.default_connection!r} does not store failures."
        )
    record = await drv.find_failed(fail_uuid)
    if record is None:
        raise QueueError(f"Failed job {fail_uuid!r} not found.")
    unreadable = f"Failed job {fail_uuid!r} can't be read, so it can't run again."
    try:
        env = JobEnvelope.from_json(str(record["payload"]))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise QueueError(unreadable) from exc
    if env.job_name == UNREADABLE_JOB:
        raise QueueError(unreadable)
    # Retrying by hand always runs the job: a cancelled batch would drop it, and so would a newer
    # dispatch of a debounced job. The batch has counted the job already.
    env = replace(
        env,
        attempts=0,
        available_at=now_ts(manager.clock),
        batch_id=None,
        debounce_key=None,
        unknown_since=None,
    )
    target = record.get("connection") or connection or manager.default_connection
    if target not in manager.driver_names():
        raise QueueError(f"The job's queue connection {target!r} no longer exists.")
    target_drv = manager.use(target)
    # The record goes last, so that a crash loses no job. The claim keeps a second click, which has
    # read the record too, from queueing the job twice.
    claim = job_cache_key("retry", fail_uuid)
    if manager.cache is not None and not await manager.cache.add(claim, 1, ttl=_RETRY_CLAIM):
        raise QueueError(f"Failed job {fail_uuid!r} is being retried already.")
    try:
        requeued = await push_unique(manager, env, target_drv.push, driver=target_drv)
        if requeued is None:
            raise QueueError(f"Unique job {env.job_name!r} is already queued.")
    except BaseException:
        if manager.cache is not None:
            await manager.cache.forget(claim)
        raise
    await drv.forget_failed(fail_uuid)
    return requeued
