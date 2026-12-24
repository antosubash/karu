"""Helper functions for QueueManager envelope building, unique locks, and shared guards."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu._internal.scope import chosen_locale, get_hidden_log_attrs
from karu.cache.stores_local import MemoryStore
from karu.queue._debounce import debounce_key_for
from karu.queue.chains import MemoryBatchStore
from karu.queue.contracts import Failer, JobEnvelope, QueueError, now_ts
from karu.queue.job import JobRegistry, job_options_of
from karu.tracing.context import active_tracer, resolve_app_tracer

__all__ = [
    "acquire_unique",
    "assert_shared_batch_store",
    "assert_shared_cache",
    "build_envelope",
    "envelope_to_row",
    "is_memory_cache",
    "is_shared_driver",
    "push_many",
    "queue_span_attrs",
    "queue_tracer",
    "release_unique",
    "release_unique_many",
    "retry_failed_impl",
    "unique_key_for",
]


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
    """Compute a deterministic SHA-256 lock key for a unique job."""
    custom = getattr(job_obj, "unique_id", None)
    if callable(custom):
        raw = str(custom())
    elif isinstance(custom, str) and custom:
        raw = custom
    else:
        raw = f"{job_name}:{sorted(payload.items())}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"karu:q:unique:{digest}"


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
) -> tuple[JobEnvelope, bool, float, bool]:
    """Serialize job via allowlist and build its JobEnvelope plus dispatch flags."""
    job_name, payload = registry.serialize(job_obj)
    opts = job_options_of(job_obj)
    now = now_ts(clock)
    delay_sec = max(0.0, float(delay)) if delay is not None else 0.0
    unique = bool(opts["unique"])
    unique_for = float(opts["unique_for"])
    unique_key = unique_key_for(job_obj, job_name, payload) if unique else None
    # A chain or batch waits for each of its jobs, so none of them may be dropped.
    debounced = opts["debounce_for"] is not None and chain_id is None and batch_id is None
    if debounced:
        delay_sec = max(delay_sec, opts["debounce_for"])
    env = JobEnvelope(
        id=uuid.uuid4().hex,
        job_name=job_name,
        payload=payload,
        queue=queue if queue is not None else opts["queue"],
        attempts=0,
        max_tries=opts["tries"],
        backoff=opts["backoff"],
        timeout=opts["timeout"],
        available_at=now + delay_sec,
        created_at=now,
        unique_key=unique_key,
        unique_owner=None,
        chain=chain,
        chain_id=chain_id,
        batch_id=batch_id,
        hidden_log_attrs=get_hidden_log_attrs(),
        debounce_key=debounce_key_for(job_obj, job_name) if debounced else None,
        locale=chosen_locale(),
    )
    return env, unique, unique_for, bool(opts["after_commit"])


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
    unique_for: float,
    *,
    driver: Any = None,
    allow_local_cache: bool = False,
) -> JobEnvelope | None:
    """Acquire bounded unique-job lock and return updated envelope with owner token."""
    if envelope.unique_key is None:
        return envelope
    assert_shared_cache(cache, driver, "Unique jobs", allow_local_cache=allow_local_cache)
    lock = cache.lock(envelope.unique_key, seconds=unique_for)
    if not await lock.acquire():
        return None
    return replace(envelope, unique_owner=lock.owner)


async def release_unique(cache: Any, envelope: JobEnvelope) -> None:
    """Release owner-checked unique-job lock if present."""
    if envelope.unique_key is None or envelope.unique_owner is None or cache is None:
        return
    lock = cache.restore_lock(envelope.unique_key, envelope.unique_owner)
    await lock.release()


async def release_unique_many(cache: Any, envelopes: Sequence[JobEnvelope]) -> None:
    """Best-effort release of unique-job locks acquired before a failed push."""
    for env in envelopes:
        await release_unique(cache, env)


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
        "karu.job.name": envelope.job_name,
    }


async def push_many(driver: Any, envelopes: list[JobEnvelope]) -> None:
    if not envelopes:
        return
    if hasattr(driver, "bulk"):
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
    env = JobEnvelope.from_json(str(record["payload"]))
    requeued = replace(env, attempts=0, available_at=now_ts(manager.clock), unique_owner=None)
    # Retrying by hand always runs the job, even if a newer dispatch ran in the meantime.
    requeued = replace(requeued, debounce_key=None)
    target_conn = str(record.get("connection") or connection or manager.default_connection)
    target_drv = manager.use(target_conn)
    acquired_env: JobEnvelope | None = None
    if requeued.unique_key is not None:
        acquired = await manager._acquire_unique(
            requeued, manager.unique_for_envelope(requeued), driver=target_drv
        )
        if acquired is None:
            raise QueueError(f"Unique job {requeued.job_name!r} is already queued.")
        requeued = acquired
        acquired_env = acquired
    try:
        await target_drv.push(requeued)
    except BaseException:
        if acquired_env is not None:
            await manager.release_unique_lock(acquired_env)
        raise
    await drv.forget_failed(fail_uuid)
    return requeued
