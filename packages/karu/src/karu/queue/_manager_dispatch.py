"""Bulk, chain, and batch dispatch helpers with after_commit partitioning and lock cleanup."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from karu._internal.scope import current_tx
from karu.queue._manager_helpers import (
    assert_shared_batch_store,
    push_many,
    release_unique_many,
)
from karu.queue.chains import Batch
from karu.queue.contracts import Failer, JobEnvelope, QueueError, now_ts

__all__ = [
    "dispatch_batch_impl",
    "dispatch_bulk_impl",
    "dispatch_chain_impl",
    "dispatch_single_impl",
    "retry_failed_impl",
]


async def dispatch_single_impl(
    manager: Any,
    job_obj: Any,
    *,
    queue: str | None = None,
    delay: float | None = None,
    connection: str | None = None,
    after_commit: bool | None = None,
) -> JobEnvelope | None:
    env, unique, unique_for, default_defer = manager._build_envelope(
        job_obj, queue=queue, delay=delay
    )
    should_defer = default_defer if after_commit is None else bool(after_commit)
    target_conn = manager.default_connection if connection is None else connection

    async def _commit_push() -> JobEnvelope | None:
        if manager.interceptor is not None:
            manager.interceptor(
                "push", {"job": job_obj, "envelope": env, "connection": target_conn}
            )
            return env
        drv = manager._drivers.get(target_conn)
        final_env = env
        acquired_env: JobEnvelope | None = None
        if unique:
            acquired = await manager._acquire_unique(env, unique_for, driver=drv)
            if acquired is None:
                return None
            final_env = acquired
            acquired_env = acquired
        try:
            await manager.use(target_conn).push(final_env)
        except BaseException:
            if acquired_env is not None:
                await manager.release_unique_lock(acquired_env)
            raise
        return final_env

    result: JobEnvelope | None = await manager._run_maybe_after_commit(
        _commit_push, use_after_commit=should_defer
    )
    return result


async def _push_items(
    manager: Any,
    items: list[tuple[Any, JobEnvelope, bool, float]],
    target_conn: str,
) -> list[JobEnvelope]:
    if not items:
        return []
    if manager.interceptor is not None:
        envs: list[JobEnvelope] = []
        for job_obj, env, _, _ in items:
            manager.interceptor(
                "push", {"job": job_obj, "envelope": env, "connection": target_conn}
            )
            envs.append(env)
        return envs
    drv = manager.use(target_conn)
    acquired_locks: list[JobEnvelope] = []
    ready_envs: list[JobEnvelope] = []
    try:
        for _, env, unique, unique_for in items:
            if unique:
                acquired = await manager._acquire_unique(env, unique_for, driver=drv)
                if acquired is None:
                    continue
                acquired_locks.append(acquired)
                ready_envs.append(acquired)
            else:
                ready_envs.append(env)
        await push_many(drv, ready_envs)
    except BaseException:
        await release_unique_many(manager.cache, acquired_locks)
        raise
    return ready_envs


async def dispatch_bulk_impl(
    manager: Any,
    jobs: Any,
    *,
    queue: str | None = None,
    delay: float | None = None,
    connection: str | None = None,
    after_commit: bool | None = None,
) -> list[JobEnvelope]:
    job_list = list(jobs)
    if not job_list:
        return []
    target_conn = manager.default_connection if connection is None else connection
    immediate: list[tuple[Any, JobEnvelope, bool, float]] = []
    deferred: list[tuple[Any, JobEnvelope, bool, float]] = []
    in_tx = current_tx() is not None
    for job_obj in job_list:
        env, unique, unique_for, default_defer = manager._build_envelope(
            job_obj, queue=queue, delay=delay
        )
        should_defer = default_defer if after_commit is None else bool(after_commit)
        entry = (job_obj, env, unique, unique_for)
        if in_tx and should_defer:
            deferred.append(entry)
        else:
            immediate.append(entry)
    pushed = await _push_items(manager, immediate, target_conn)
    if deferred:

        async def _commit_deferred() -> list[JobEnvelope]:
            return await _push_items(manager, deferred, target_conn)

        await manager._run_maybe_after_commit(_commit_deferred, use_after_commit=True)
    return pushed


async def dispatch_chain_impl(
    manager: Any,
    jobs: Any,
    *,
    queue: str | None = None,
    connection: str | None = None,
    catch_fn: Any = None,
    after_commit: bool | None = None,
) -> JobEnvelope | None:
    if not jobs:
        return None
    chain_id = uuid.uuid4().hex
    serialized_rest: list[dict[str, Any]] = []
    for next_job in jobs[1:]:
        env, _, _, _ = manager._build_envelope(next_job, queue=queue, chain_id=chain_id)
        data = env.to_dict()
        data["_chain_id"] = chain_id
        serialized_rest.append(data)
    first_env, unique, unique_for, default_defer = manager._build_envelope(
        jobs[0], queue=queue, chain=tuple(serialized_rest), chain_id=chain_id
    )
    should_defer = default_defer if after_commit is None else bool(after_commit)
    if catch_fn is not None:
        manager.register_chain_catch(chain_id, catch_fn)
    target_conn = manager.default_connection if connection is None else connection

    async def _commit_chain() -> JobEnvelope | None:
        if manager.interceptor is not None:
            manager.interceptor(
                "chain", {"jobs": list(jobs), "envelope": first_env, "connection": target_conn}
            )
            return first_env
        drv = manager.use(target_conn)
        final_env = first_env
        acquired_env: JobEnvelope | None = None
        if unique:
            acquired = await manager._acquire_unique(first_env, unique_for, driver=drv)
            if acquired is None:
                return None
            final_env = acquired
            acquired_env = acquired
        try:
            await drv.push(final_env)
        except BaseException:
            if acquired_env is not None:
                await manager.release_unique_lock(acquired_env)
            raise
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
    after_commit: bool | None = None,
) -> Any:
    job_list = list(jobs)
    target_conn = manager.default_connection if connection is None else connection
    drv = manager.use(target_conn) if manager.interceptor is None else None
    if drv is not None:
        assert_shared_batch_store(drv, manager.batches)
    bid = uuid.uuid4().hex
    built = [manager._build_envelope(j, queue=queue, batch_id=bid) for j in job_list]
    should_defer = (
        any(b[3] for b in built) if (after_commit is None and built) else bool(after_commit)
    )
    options = {"allow_failures": allow_failures}

    async def _create_and_publish() -> Batch:
        batch = await manager.batches.create(
            name=name,
            total_jobs=len(job_list),
            options=options,
            batch_id=bid,
            then_fn=then_fn,
            catch_fn=catch_fn,
            finally_fn=finally_fn,
        )
        if manager.interceptor is not None:
            manager.interceptor(
                "batch", {"batch": batch, "jobs": job_list, "connection": target_conn}
            )
            return batch
        await push_many(manager.use(target_conn), [b[0] for b in built])
        return batch

    if current_tx() is not None and should_defer:
        now = now_ts(manager.clock)
        placeholder = Batch(
            id=bid,
            name=name,
            total_jobs=len(job_list),
            pending_jobs=len(job_list),
            failed_jobs=0,
            options=options,
            created_at=now,
            finished_at=now if len(job_list) == 0 else None,
        )
        await manager._run_maybe_after_commit(_create_and_publish, use_after_commit=True)
        return placeholder
    return await _create_and_publish()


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
