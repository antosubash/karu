"""Bulk, chain, and batch dispatch helpers with after_commit partitioning and lock cleanup."""

from __future__ import annotations

import contextlib
import inspect
import uuid
from dataclasses import replace
from typing import Any

from karu._internal.protocols import NoOpTracer
from karu._internal.scope import after_commit as schedule_after_commit
from karu._internal.scope import current_tx
from karu.metrics.collectors import record_queue_job
from karu.queue._debounce import plan_debounce, record_debounce
from karu.queue._manager_helpers import (
    assert_shared_batch_store,
    push_many,
    queue_span_attrs,
    queue_tracer,
    release_unique_many,
    retry_failed_impl,
)
from karu.queue._worker_exec import log_job_event
from karu.queue.callbacks import as_callback_list, encode_batch_callbacks, encode_callback
from karu.queue.chains import Batch, BatchOutcome
from karu.queue.contracts import JobEnvelope, now_ts
from karu.queue.drivers_local import SyncDriver

__all__ = [
    "dispatch_batch_impl",
    "dispatch_bulk_impl",
    "dispatch_chain_impl",
    "dispatch_single_impl",
    "retry_failed_impl",
]


async def _push_one_observed(manager: Any, drv: Any, envelope: JobEnvelope) -> None:
    is_sync = isinstance(drv, SyncDriver)
    if is_sync:
        record_queue_job(manager.app, envelope.queue, "dispatched")
    tracer = queue_tracer(manager)
    span_cm: Any = (
        contextlib.nullcontext(None)
        if isinstance(tracer, NoOpTracer)
        else tracer.start_span("queue.dispatch", queue_span_attrs(envelope))
    )
    async with span_cm as span:
        try:
            await drv.push(envelope)
        except BaseException as exc:
            if span is not None:
                span.record_exception(exc)
            raise
    if not is_sync:
        record_queue_job(manager.app, envelope.queue, "dispatched")


async def _push_many_observed(manager: Any, drv: Any, envelopes: list[JobEnvelope]) -> None:
    if not envelopes:
        return
    if len(envelopes) == 1:
        await _push_one_observed(manager, drv, envelopes[0])
        return
    is_sync = isinstance(drv, SyncDriver)
    tracer = queue_tracer(manager)
    queues = {env.queue for env in envelopes}
    span_cm: Any = (
        contextlib.nullcontext(None)
        if isinstance(tracer, NoOpTracer)
        else tracer.start_span(
            "queue.dispatch",
            {
                "messaging.system": "karu",
                "messaging.destination.name": next(iter(queues))
                if len(queues) == 1
                else "multiple",
                "messaging.batch.message_count": len(envelopes),
            },
        )
    )
    async with span_cm as span:
        try:
            if is_sync:
                for env in envelopes:
                    record_queue_job(manager.app, env.queue, "dispatched")
                    await drv.push(env)
            else:
                await push_many(drv, envelopes)
        except BaseException as exc:
            if span is not None:
                span.record_exception(exc)
            raise
    if not is_sync:
        for env in envelopes:
            record_queue_job(manager.app, env.queue, "dispatched")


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
        if env.debounce_key is not None:
            pushed = await _push_items(manager, [(job_obj, env, False, 0.0)], target_conn)
            return pushed[0]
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
            await _push_one_observed(manager, manager.use(target_conn), final_env)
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
    debounced: list[tuple[str, JobEnvelope]] = []
    last_of_group = {env.debounce_key: env.id for _, env, _, _ in items}
    try:
        for job_obj, env, unique, unique_for in items:
            if unique:
                acquired = await manager._acquire_unique(env, unique_for, driver=drv)
                if acquired is None:
                    continue
                acquired_locks.append(acquired)
                ready_envs.append(acquired)
            elif env.debounce_key is not None and not isinstance(drv, SyncDriver):
                planned = await plan_debounce(
                    manager,
                    job_obj,
                    env,
                    driver=drv,
                    replaced=last_of_group[env.debounce_key] != env.id,
                )
                debounced.append((env.debounce_key, planned))
                ready_envs.append(planned)
            elif env.debounce_key is not None:
                ready_envs.append(replace(env, debounce_key=None))
            else:
                ready_envs.append(env)
        await _push_many_observed(manager, drv, ready_envs)
    except BaseException:
        await release_unique_many(manager.cache, acquired_locks)
        raise
    if debounced:
        await _record_debounced(manager, debounced)
    return ready_envs


async def _record_debounced(manager: Any, items: list[tuple[str, JobEnvelope]]) -> None:
    async def _record() -> None:
        for key, envelope in items:
            try:
                await record_debounce(manager, key, envelope)
            except Exception as exc:
                # The job is queued. Without the record an older one may run as well.
                log_job_event(
                    manager, "warning", "queue.job.debounce_failed", envelope, error=str(exc)
                )

    # The queue may share the open transaction, and a rollback must not replace the previous job.
    if current_tx() is None:
        await _record()
    else:
        result = schedule_after_commit(_record)
        if inspect.isawaitable(result):
            await result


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
    catch_specs = tuple(
        encode_callback(manager.registry, cb, where="Chain catch")
        for cb in as_callback_list(catch_fn)
    )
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
    first_env = replace(first_env, chain_catch=catch_specs)
    should_defer = default_defer if after_commit is None else bool(after_commit)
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
            await _push_one_observed(manager, drv, final_env)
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
    callbacks = encode_batch_callbacks(
        manager.registry,
        {
            "then": as_callback_list(then_fn),
            "catch": as_callback_list(catch_fn),
            "finally": as_callback_list(finally_fn),
        },
    )
    bid = uuid.uuid4().hex
    built = [manager._build_envelope(j, queue=queue, batch_id=bid) for j in job_list]
    should_defer = (
        any(b[3] for b in built) if (after_commit is None and built) else bool(after_commit)
    )
    options: dict[str, Any] = {"allow_failures": allow_failures}
    if callbacks:
        options["callbacks"] = callbacks
        options["connection"] = target_conn
        if queue is not None:
            options["queue"] = queue

    async def _create_and_publish() -> Batch:
        batch = await manager.batches.create(
            name=name,
            total_jobs=len(job_list),
            options=options,
            batch_id=bid,
        )
        if manager.interceptor is not None:
            manager.interceptor(
                "batch", {"batch": batch, "jobs": job_list, "connection": target_conn}
            )
            return batch
        await _push_many_observed(manager, manager.use(target_conn), [b[0] for b in built])
        if batch.finished():
            await manager.settle_batch(BatchOutcome(batch, finished_now=True))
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
