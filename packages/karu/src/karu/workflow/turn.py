"""One turn of a workflow run: replay its history, go on until it waits or ends, and save that."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from karu._internal.json import encode_json_str
from karu._internal.signals import being_cancelled
from karu.workflow.durations import STEP_TIMEOUT
from karu.workflow.engine import WorkflowContext
from karu.workflow.job import QUEUE_TIMER_FIRST
from karu.workflow.replay import failures_behind, is_failure, is_turn_end
from karu.workflow.types import (
    _UNSET,
    TERMINAL_STATUSES,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    _BackendFailedError,
    _RefusedError,
    _SuspendWorkflowError,
    _TurnLostError,
    error_text,
)

if TYPE_CHECKING:
    from karu.workflow.manager import WorkflowManager

__all__ = ["run_turn"]

_logger = logging.getLogger("karu.workflow")


async def run_turn(manager: WorkflowManager, run: WorkflowRun) -> WorkflowRun | None:
    """Execute one turn of ``run``, which the caller has claimed, and return its new state."""
    async with _holding(manager, run):
        ended = await _replay(manager, run)
    if ended is not None and ended.status == "cancelled":
        await _release(manager, run)
    return ended


async def _release(manager: WorkflowManager, run: WorkflowRun) -> None:
    """Let a cancelled run be retried from now on, not only once its lease has expired."""
    try:
        await manager._renew_lease(run, seconds=0)
    except Exception:
        _logger.exception("Could not release the lease of workflow run %s.", run.id)


async def _replay(manager: WorkflowManager, run: WorkflowRun) -> WorkflowRun | None:
    if (workflow_cls := manager._registry.get(run.name)) is None:
        error = f"WorkflowError: Workflow {run.name!r} is not registered."
        return await _finish(manager, run, "failed", error=error)
    ctx = WorkflowContext(run, manager, await manager.store.list_events(run.id))
    async with manager._tracer().start_span(
        "workflow.run", {"karu.workflow.name": run.name, "karu.workflow.run_id": run.id}
    ) as span:
        try:
            return await _execute(manager, run, workflow_cls, ctx, span)
        except BaseException:
            await ctx.abandon()
            raise


async def _execute(
    manager: WorkflowManager, run: WorkflowRun, workflow_cls: type[Any], ctx: Any, span: Any
) -> WorkflowRun | None:
    status: WorkflowStatus = "completed"
    result: Any = _UNSET
    error: str | None = None
    undoes: tuple[tuple[str, str], ...] = ()
    failed = False  # with an error of its own, not one that passes on the end of the turn
    try:
        result = await _run_body(manager, run, workflow_cls, ctx)
        if ctx.ended is None:
            encode_json_str(result)
    except BaseException as exc:
        if being_cancelled():
            raise
        if ctx.ended is None and not is_failure(exc):
            raise
        status = "cancelled" if isinstance(exc, WorkflowCancelledError) else "failed"
        result, error, undoes = _UNSET, error_text(exc), failures_behind(exc)
        failed = not is_turn_end(exc)
        if failed and status == "failed":
            span.record_exception(exc)

    await ctx.close()
    # Decides also when the workflow caught the exception and went on.
    if isinstance(ctx.ended, _TurnLostError):
        await _save_undoes(manager, run, ctx.with_failures_beside(undoes))  # if it was cancelled
        return await manager.store.get_run(run.id)
    if isinstance(ctx.ended, _BackendFailedError):
        if not ctx.ended.is_permanent:
            raise ctx.ended.error
        status, result, undoes = "failed", _UNSET, ()
        error = _refusal(ctx.ended)
        span.record_exception(WorkflowError(error))
    if isinstance(ctx.ended, _RefusedError):
        # Not "cancelled" after a cancelled child: the code has to change before a retry.
        status, result, error = "failed", _UNSET, str(ctx.ended)
        span.record_exception(WorkflowError(error))
    # An error next to a wait ends the run, unless the workflow handles it.
    if isinstance(ctx.ended, _SuspendWorkflowError) and not failed:
        span.set_attribute("karu.workflow.status", "waiting")
        return await _wait(manager, run, ctx.ended)
    span.set_attribute("karu.workflow.status", status)
    if status != "completed":
        await _save_undoes(manager, run, ctx.with_failures_beside(undoes))
    try:
        return await _finish(manager, run, status, result=result, error=error, ctx=ctx)
    except _BackendFailedError as exc:
        if not exc.is_permanent or status != "completed":
            raise exc.error from None
        error = _refusal(exc)
        span.record_exception(WorkflowError(error))
        return await _finish(manager, run, "failed", error=error)
    except _TurnLostError:
        return await manager.store.get_run(run.id)


async def _run_body(
    manager: WorkflowManager, run: WorkflowRun, workflow_cls: type[Any], ctx: Any
) -> Any:
    """Run the workflow's code in a task of its own.

    If the turn is cancelled, for example by a worker that stops, it has to end before the workflow
    hears of it. A ``finally`` in the workflow would otherwise start its cleanup steps.
    """

    async def _body() -> Any:
        ctx._root.task = asyncio.current_task()
        try:
            return await workflow_cls().run(ctx, dict(run.payload))
        finally:
            ctx._root.closed = True  # at once, before a task that it left behind goes on

    body = asyncio.create_task(_body())
    try:
        while not (await asyncio.wait({body}, timeout=manager._lease_seconds / 3))[0]:
            if ctx.idle_seconds() > STEP_TIMEOUT.total_seconds():
                await ctx.abandon(also=body)
                raise WorkflowError(
                    f"Workflow {run.name!r} took more than {STEP_TIMEOUT} outside its steps."
                )
            if ctx.idle_seconds() > 0 and await _is_lost(manager, run):
                await ctx.interrupt(body)
    except asyncio.CancelledError:
        await ctx.interrupt(body)
        raise
    return body.result()


async def _is_lost(manager: WorkflowManager, run: WorkflowRun) -> bool:
    """Whether the run was cancelled or taken over, as far as the store can tell."""
    try:
        return await manager._renew_lease(run) != "running"
    except Exception:
        return False


def _refusal(failure: _BackendFailedError) -> str:
    # A database error without its statement, parameters and details: they may hold secrets.
    error = getattr(failure.error, "orig", None) or failure.error
    return f"The workflow store refused to go on: {error_text(error).partition('\n')[0]}"


async def _save_undoes(
    manager: WorkflowManager, run: WorkflowRun, undoes: tuple[tuple[str, str], ...]
) -> None:
    """Note which failures end the run, for ``retry()``."""
    if not undoes:
        return
    with contextlib.suppress(WorkflowLeaseLostError, WorkflowNotFoundError):
        await manager.store.record_event(
            run.id,
            "run_failed",
            run.lease_token or "",
            {"undoes": undoes},
            lease_token=run.lease_token,
            now=manager._now(),
        )


async def _wait(
    manager: WorkflowManager, run: WorkflowRun, reason: _SuspendWorkflowError
) -> WorkflowRun | None:
    """Save what the run waits for, and make sure that something wakes it up."""
    # Queue a long timer before saving the wait: a worker that dies in between then leaves a run
    # that is taken over, not one that sleeps forever.
    early = reason.wake_at is not None and reason.wake_at - manager._now() >= QUEUE_TIMER_FIRST
    if early:
        if (await manager.status(run.id)).status != "running":  # cancelled
            return await manager.store.get_run(run.id)
        await _enqueue(manager, run, reason)
    updated = await manager.store.transition_status(
        run.id,
        "waiting",
        expected_statuses=("running",),
        lease_token=run.lease_token,
        wake_at=reason.wake_at,
        waiting_signal=reason.waiting_signal,
        now=manager._now(),
    )
    if updated is None:
        return await manager.store.get_run(run.id)
    try:
        if await _has_arrived(manager, run, reason):
            await manager._enqueue(
                run.id,
                workflow_name=run.name,
                queue=run.queue,
                child_ended=reason.waiting_child_id is not None,
            )
        elif reason.wake_at is not None and not early:
            await _enqueue(manager, run, reason)
    except BaseException:
        # Have the repeated job go on: it would find a run that waits for a later timer.
        with contextlib.suppress(Exception):
            await manager.store.transition_status(
                run.id,
                "pending",
                expected_statuses=("waiting",),
                wake_at=None,
                waiting_signal=None,
                now=manager._now(),
            )
        raise
    return updated


async def _enqueue(
    manager: WorkflowManager, run: WorkflowRun, reason: _SuspendWorkflowError
) -> None:
    await manager._enqueue(run.id, workflow_name=run.name, queue=run.queue, wake_at=reason.wake_at)


async def _has_arrived(
    manager: WorkflowManager, run: WorkflowRun, reason: _SuspendWorkflowError
) -> bool:
    """Whether the signal or child came while the wait was being saved, too early to wake it."""
    if reason.waiting_signal is not None:
        return await manager.store.has_pending_signal(run.id, reason.waiting_signal)
    if reason.waiting_child_id is not None:
        child = await manager.store.get_run(reason.waiting_child_id)
        return child is not None and child.status in TERMINAL_STATUSES
    return False


async def _finish(
    manager: WorkflowManager,
    run: WorkflowRun,
    status: WorkflowStatus,
    *,
    result: Any = _UNSET,
    error: str | None = None,
    ctx: Any = None,
) -> WorkflowRun | None:
    now = manager._now()

    async def _save() -> WorkflowRun | None:
        return await manager.store.transition_status(
            run.id,
            status,
            expected_statuses=("running",),
            lease_token=run.lease_token,
            result=result,
            error=error,
            wake_at=None,
            waiting_signal=None,
            completed_at=now,
            now=now,
        )

    updated = await (_save() if ctx is None else ctx._store_call(_save, may_refuse=True))
    if updated is None:
        updated = await manager.store.get_run(run.id)
        if updated is None or (updated.status, updated.completed_at) != (status, now):
            return updated
        # It was saved after all, although the store said that it failed.
    if status == "cancelled":
        await _release(manager, run)  # a listener may retry it
    await manager._after_end(updated)
    return updated


@contextlib.asynccontextmanager
async def _holding(manager: WorkflowManager, run: WorkflowRun) -> AsyncGenerator[None]:
    """Keep ``run`` leased for the block, and hand it back if the block fails.

    That happens on worker shutdown, a job timeout, and a store or queue that is down.
    """
    renewal = asyncio.create_task(_renew_until_cancelled(manager, run))
    try:
        yield
    except BaseException:
        # If this fails too, the lease expires on its own.
        with contextlib.suppress(Exception):
            await manager.store.transition_status(
                run.id,
                "pending",
                expected_statuses=("running",),
                lease_token=run.lease_token,
                now=manager._now(),
            )
        raise
    finally:
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)


async def _renew_until_cancelled(manager: WorkflowManager, run: WorkflowRun) -> None:
    """Renew the lease until it is lost; a store that can't be reached doesn't end the turn."""
    while True:
        await asyncio.sleep(manager._lease_seconds / 3)
        try:
            if await manager._renew_lease(run) is None:
                return
        except Exception:
            _logger.exception("Could not renew the lease of workflow run %s.", run.id)
