"""Helper functions for QueueManager envelope building, unique locks, and hooks."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from typing import Any

from karu._internal.protocols import Clock
from karu._internal.scope import get_hidden_log_attrs
from karu.queue.contracts import JobEnvelope, QueueError, now_ts
from karu.queue.job import JobRegistry, job_options_of

__all__ = [
    "acquire_unique",
    "build_envelope",
    "dispatch_batch_impl",
    "dispatch_bulk_impl",
    "dispatch_chain_impl",
    "envelope_to_row",
    "release_unique",
    "unique_key_for",
]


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
        batch_id=batch_id,
        hidden_log_attrs=get_hidden_log_attrs(),
    )
    return env, unique, unique_for, bool(opts["after_commit"])


async def acquire_unique(
    cache: Any, envelope: JobEnvelope, unique_for: float
) -> JobEnvelope | None:
    """Acquire bounded unique-job lock and return updated envelope with owner token."""
    if envelope.unique_key is None:
        return envelope
    if cache is None:
        raise QueueError("Unique jobs require a cache store on QueueManager.")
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


async def push_many(driver: Any, envelopes: list[JobEnvelope]) -> None:
    if not envelopes:
        return
    if hasattr(driver, "bulk"):
        await driver.bulk(envelopes)
    else:
        for env in envelopes:
            await driver.push(env)


async def dispatch_bulk_impl(
    manager: Any,
    jobs: Any,
    *,
    queue: str | None = None,
    delay: float | None = None,
    connection: str | None = None,
    after_commit: bool | None = None,
) -> list[JobEnvelope]:
    built = [manager._build_envelope(j, queue=queue, delay=delay) for j in jobs]
    if not built:
        return []
    should_defer = all(b[3] for b in built) if after_commit is None else bool(after_commit)
    target_conn = manager.default_connection if connection is None else connection

    async def _commit_bulk() -> list[JobEnvelope]:
        if manager.interceptor is not None:
            envs: list[JobEnvelope] = []
            for job_obj, (env, _, _, _) in zip(jobs, built, strict=True):
                manager.interceptor(
                    "push", {"job": job_obj, "envelope": env, "connection": target_conn}
                )
                envs.append(env)
            return envs
        ready_envs: list[JobEnvelope] = []
        for env, unique, unique_for, _ in built:
            if unique:
                acquired = await manager._acquire_unique(env, unique_for)
                if acquired is None:
                    continue
                ready_envs.append(acquired)
            else:
                ready_envs.append(env)
        await push_many(manager.use(target_conn), ready_envs)
        return ready_envs

    result = await manager._run_maybe_after_commit(_commit_bulk, use_after_commit=should_defer)
    return [] if result is None else list(result)


async def dispatch_chain_impl(
    manager: Any,
    jobs: Any,
    *,
    queue: str | None = None,
    connection: str | None = None,
    catch_fn: Any = None,
) -> JobEnvelope | None:
    if not jobs:
        return None
    chain_id = uuid.uuid4().hex
    serialized_rest: list[dict[str, Any]] = []
    for next_job in jobs[1:]:
        env, _, _, _ = manager._build_envelope(next_job, queue=queue)
        data = env.to_dict()
        data["_chain_id"] = chain_id
        serialized_rest.append(data)
    first_env, unique, unique_for, should_defer = manager._build_envelope(
        jobs[0], queue=queue, chain=tuple(serialized_rest)
    )
    if catch_fn is not None:
        manager.register_chain_catch(chain_id, catch_fn)
    target_conn = manager.default_connection if connection is None else connection

    async def _commit_chain() -> JobEnvelope | None:
        if manager.interceptor is not None:
            manager.interceptor(
                "chain", {"jobs": list(jobs), "envelope": first_env, "connection": target_conn}
            )
            return first_env
        final_env = first_env
        if unique:
            acquired = await manager._acquire_unique(first_env, unique_for)
            if acquired is None:
                return None
            final_env = acquired
        await manager.use(target_conn).push(final_env)
        return final_env

    result: JobEnvelope | None = await manager._run_maybe_after_commit(
        _commit_chain, use_after_commit=should_defer
    )
    return result


async def dispatch_batch_impl(
    manager: Any,
    jobs: Any,
    *,
    name: str = "",
    allow_failures: bool = False,
    queue: str | None = None,
    connection: str | None = None,
    then_fn: Any = None,
    catch_fn: Any = None,
    finally_fn: Any = None,
) -> Any:
    target_conn = manager.default_connection if connection is None else connection
    batch = await manager.batches.create(
        name=name,
        total_jobs=len(jobs),
        options={"allow_failures": allow_failures},
        then_fn=then_fn,
        catch_fn=catch_fn,
        finally_fn=finally_fn,
    )
    if manager.interceptor is not None:
        manager.interceptor(
            "batch", {"batch": batch, "jobs": list(jobs), "connection": target_conn}
        )
        return batch
    envs = [manager._build_envelope(j, queue=queue, batch_id=batch.id)[0] for j in jobs]
    await push_many(manager.use(target_conn), envs)
    return batch
