"""Bulk, chain, and batch dispatch helpers with after_commit partitioning and lock cleanup."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from karu._internal.scope import current_tx, is_after_commit
from karu.metrics.collectors import record_queue_job
from karu.queue._debounce import plan_debounce, record_debounce
from karu.queue._manager_helpers import (
    assert_shared_batch_store,
    push_many,
    push_unique,
    queue_span_attrs,
    queue_tracer,
)
from karu.queue._report import log_job_event, report_queue_error
from karu.queue.callbacks import as_callback_list, encode_batch_callbacks, encode_callback
from karu.queue.chains import Batch, BatchOutcome
from karu.queue.contracts import JobEnvelope, now_ts, runs_inline
from karu.tracing.context import active_traceparent

__all__ = [
    "dispatch_batch_impl",
    "dispatch_bulk_impl",
    "dispatch_chain_impl",
    "dispatch_single_impl",
]


async def _push_observed(
    manager: Any, drv: Any, envelopes: list[JobEnvelope], *, ignore_failures: bool = False
) -> None:
    """Push ``envelopes`` in one tracing span; ``ignore_failures`` applies to the sync queue."""
    if not envelopes:
        return
    if len(envelopes) == 1:
        attrs = queue_span_attrs(envelopes[0])
    else:
        queues = {env.queue for env in envelopes}
        attrs = {
            "messaging.system": "karu",
            "messaging.destination.name": queues.pop() if len(queues) == 1 else "multiple",
            "messaging.batch.message_count": len(envelopes),
        }
    async with queue_tracer(manager).start_span("queue.dispatch", attrs) as span:
        try:
            if runs_inline(drv):
                await _run_inline(manager, drv, envelopes, ignore_failures=ignore_failures)
            else:
                # Jobs from outside a trace join this span's, if there is a tracer. The others stay
                # in the trace they were built in, which may have ended before the commit.
                here = active_traceparent()
                await push_many(
                    drv, [replace(e, traceparent=e.traceparent or here) for e in envelopes]
                )
                for env in envelopes:
                    record_queue_job(manager.app, env.queue, "dispatched")
        except BaseException as exc:
            span.record_exception(exc)
            raise


async def _run_inline(
    manager: Any, drv: Any, envelopes: list[JobEnvelope], *, ignore_failures: bool
) -> None:
    """Run every job, as a worker would, and only then raise the first error."""
    first_error: Exception | None = None
    for env in envelopes:
        record_queue_job(manager.app, env.queue, "dispatched")
        try:
            await drv.push(env)
        except Exception as exc:
            if is_after_commit():
                # Raising would fail a write that is saved already, and stop the jobs after it.
                await report_queue_error(
                    manager, "queue.job.failed", exc, job=env.job_name, job_id=env.id
                )
            else:
                first_error = first_error or exc
    if first_error is not None and not ignore_failures:
        raise first_error


async def dispatch_single_impl(
    manager: Any,
    job_obj: Any,
    *,
    queue: str | None = None,
    delay: float | None = None,
    connection: str | None = None,
    after_commit: bool | None = None,
) -> JobEnvelope | None:
    env, default_defer = manager._build_envelope(job_obj, queue=queue, delay=delay)
    target_conn = manager.default_connection if connection is None else connection

    async def _push() -> JobEnvelope | None:
        pushed = await _push_items(manager, [(job_obj, env)], target_conn)
        return pushed[0] if pushed else None

    result: JobEnvelope | None = await manager._run_maybe_after_commit(
        _push, use_after_commit=default_defer if after_commit is None else after_commit
    )
    return result


async def _push_items(
    manager: Any, items: list[tuple[Any, JobEnvelope]], target_conn: str
) -> list[JobEnvelope]:
    """Push jobs, without those whose unique lock is taken; return the envelopes as pushed."""
    if not items:
        return []
    if manager.interceptor is not None:
        for job_obj, env in items:
            manager.interceptor(
                "push", {"job": job_obj, "envelope": env, "connection": target_conn}
            )
        return [env for _, env in items]
    drv = manager.use(target_conn)
    ready: list[JobEnvelope] = []
    debounced: list[tuple[str, JobEnvelope]] = []
    last_of_group = {env.debounce_key: env.id for _, env in items}
    try:
        for job_obj, env in items:
            if env.debounce_key is None:
                acquired = await manager.acquire_unique_lock(env, driver=drv)
                if acquired is not None:
                    ready.append(acquired)
            elif runs_inline(drv):
                ready.append(replace(env, debounce_key=None))
            else:
                planned = await plan_debounce(
                    manager,
                    job_obj,
                    env,
                    driver=drv,
                    replaced=last_of_group[env.debounce_key] != env.id,
                )
                debounced.append((env.debounce_key, planned))
                ready.append(planned)
        await _push_observed(manager, drv, ready)
    except BaseException:
        for env in ready:
            await manager.release_unique_lock(env)
        raise
    if debounced:
        await _record_debounced(manager, debounced)
    return ready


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
    await manager._run_maybe_after_commit(_record, use_after_commit=True)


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
    immediate: list[tuple[Any, JobEnvelope]] = []
    deferred: list[tuple[Any, JobEnvelope]] = []
    in_tx = current_tx() is not None
    for job_obj in job_list:
        env, default_defer = manager._build_envelope(job_obj, queue=queue, delay=delay)
        should_defer = default_defer if after_commit is None else bool(after_commit)
        (deferred if in_tx and should_defer else immediate).append((job_obj, env))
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
        env, _ = manager._build_envelope(next_job, queue=queue, chain_id=chain_id)
        serialized_rest.append(env.to_dict())
    first_env, default_defer = manager._build_envelope(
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
        return await push_unique(
            manager, first_env, lambda env: _push_observed(manager, drv, [env]), driver=drv
        )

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
        any(defer for _, defer in built) if (after_commit is None and built) else bool(after_commit)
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
        envelopes = [env for env, _ in built]
        await _push_observed(
            manager, manager.use(target_conn), envelopes, ignore_failures=allow_failures
        )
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
