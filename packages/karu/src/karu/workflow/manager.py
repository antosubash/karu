"""Per-App WorkflowManager: starts, runs, signals and queries durable workflow runs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from karu._internal.json import encode_json_str
from karu._internal.protocols import Clock, NoOpTracer
from karu.tracing.context import active_tracer, resolve_app_tracer
from karu.workflow.engine import WorkflowContext
from karu.workflow.events import announce_end
from karu.workflow.job import QUEUE_TIMER_FIRST, RunWorkflowJob
from karu.workflow.maintenance import (
    PRUNE_AFTER,
    RECOVER_GRACE,
    prune_runs,
    recover_runs,
)
from karu.workflow.store import MemoryWorkflowStore, WorkflowStore
from karu.workflow.tokens import (
    RESUME_LINK_DOMAIN,
    ClaimTokenPayload,
    ResumeLinkPayload,
    resolve_claim_sign_keys,
    sign_resume_link,
    verify_claim_token_raw,
    verify_resume_link_raw,
)
from karu.workflow.types import (
    _UNSET,
    DEFAULT_LEASE_SECONDS,
    TERMINAL_STATUSES,
    RunFilter,
    RunSummary,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    _SuspendWorkflowError,
    _TurnLostError,
    resolve_now,
    validate_workflow_class,
    workflow_name_of,
)

__all__ = ["RunWorkflowJob", "WorkflowManager"]

_logger = logging.getLogger("karu.workflow")


class WorkflowManager:
    """Per-App durable workflow orchestrator with zero global mutable state."""

    def __init__(
        self,
        *,
        store: WorkflowStore | None = None,
        workflows: Sequence[type[Any]] = (),
        queue_resolver: Callable[[], Any] | None = None,
        clock: Clock | None = None,
        default_queue: str = "default",
        app: Any = None,
        encrypter: Any = None,
        events: Any = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ) -> None:
        self._store: WorkflowStore = (
            store if store is not None else MemoryWorkflowStore(clock=clock)
        )
        self._queue_resolver = queue_resolver
        self._clock = clock
        self._default_queue: str = default_queue.strip() if default_queue.strip() else "default"
        self._app = app
        self._encrypter = encrypter
        self._events = events
        self._lease_seconds = float(lease_seconds)
        self._registry: dict[str, type[Any]] = {}
        for wf_cls in workflows:
            self.register(wf_cls)

    def _claim_sign_keys(self) -> tuple[bytes, ...]:
        return resolve_claim_sign_keys(self._app, self._encrypter)

    def _tracer(self) -> Any:
        if self._app is not None:
            return resolve_app_tracer(self._app)
        return active_tracer()

    @property
    def store(self) -> WorkflowStore:
        return self._store

    def _now(self) -> datetime:
        return resolve_now(self._clock)

    def register(self, workflow_cls: type[Any]) -> type[Any]:
        """Register a Workflow class on this manager."""
        validate_workflow_class(workflow_cls)
        name = workflow_name_of(workflow_cls)
        existing = self._registry.get(name)
        if existing is not None and existing is not workflow_cls:
            raise ValueError(
                f"Duplicate workflow name {name!r}: "
                f"{existing.__qualname__} vs {workflow_cls.__qualname__}."
            )
        self._registry[name] = workflow_cls
        return workflow_cls

    def registered_workflows(self) -> tuple[type[Any], ...]:
        return tuple(self._registry.values())

    def _resolve_workflow(self, workflow_cls_or_name: type[Any] | str) -> tuple[str, type[Any]]:
        name = workflow_name_of(workflow_cls_or_name)
        cls = self._registry.get(name)
        if cls is None:
            raise WorkflowError(f"Workflow {name!r} is not registered.")
        return name, cls

    def _queue_for(self, workflow_name: str, override: str | None = None) -> str:
        if override is not None and override.strip():
            return override.strip()
        wf_cls = self._registry.get(workflow_name)
        if wf_cls is not None:
            q = getattr(wf_cls, "queue", None)
            if isinstance(q, str) and q.strip() and q.strip() != "default":
                return q.strip()
        return self._default_queue

    async def _enqueue(
        self,
        run_id: str,
        *,
        workflow_name: str,
        queue: str | None = None,
        wake_at: datetime | None = None,
    ) -> None:
        delay = None if wake_at is None else max(0.0, (wake_at - self._now()).total_seconds())
        if self._queue_resolver is None:
            return
        queue_mgr = self._queue_resolver()
        if queue_mgr is None:
            return
        if not queue_mgr.registry.is_registered(RunWorkflowJob.__karu_job_name__):
            queue_mgr.register_job(RunWorkflowJob)
        target_queue = self._queue_for(workflow_name, queue)
        if delay is not None and delay > 0.0:
            default_drv = queue_mgr.use()
            if getattr(default_drv, "supports_retry", True) is False:
                return
        await queue_mgr.dispatch(
            RunWorkflowJob(run_id, None if wake_at is None else wake_at.isoformat()),
            queue=target_queue,
            delay=delay,
        )

    async def _wake_parent(self, run: WorkflowRun) -> None:
        if not run.parent_run_id:
            return
        parent = await self._store.get_run(run.parent_run_id)
        if parent is None or parent.status != "waiting":
            return
        await self._enqueue(parent.id, workflow_name=parent.name, queue=parent.queue)

    async def start(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        run_id: str | None = None,
        queue: str | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        """Create a new workflow run and dispatch its initial turn onto the queue."""
        name, _wf_cls = self._resolve_workflow(workflow_cls_or_name)
        rid = run_id.strip() if isinstance(run_id, str) and run_id.strip() else uuid.uuid4().hex
        persisted_queue = queue.strip() if isinstance(queue, str) and queue.strip() else None
        await self._store.create_run(
            run_id=rid,
            name=name,
            payload=dict(payload) if payload is not None else {},
            parent_run_id=parent_run_id,
            queue=persisted_queue,
            now=self._now(),
        )
        await self._enqueue(rid, workflow_name=name, queue=persisted_queue)
        return rid

    async def _start_child(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None,
        *,
        run_id: str,
        parent_run_id: str,
        queue: str | None,
    ) -> None:
        """Start a child under its fixed id, or requeue one left by a turn that died halfway."""
        existing = await self._store.get_run(run_id)
        if existing is None:
            await self.start(
                workflow_cls_or_name,
                payload,
                run_id=run_id,
                parent_run_id=parent_run_id,
                queue=queue,
            )
        elif existing.status == "pending":
            await self._enqueue(run_id, workflow_name=existing.name, queue=existing.queue)

    async def signal(self, run_id: str, name: str, payload: Any = None) -> None:
        """Deliver an external signal to ``run_id`` and wake it if waiting."""
        sig_name = name.strip()
        if not sig_name:
            raise ValueError("Signal name must be a non-empty string.")
        await self._store.record_signal(run_id, sig_name, payload, now=self._now())
        run = await self._store.get_run(run_id)
        if (
            run is not None
            and run.status == "waiting"
            and (run.waiting_signal is None or run.waiting_signal == sig_name)
        ):
            await self._enqueue(run_id, workflow_name=run.name, queue=run.queue)

    async def cancel(self, run_id: str) -> WorkflowRun:
        """Cancel a non-terminal workflow run and notify its parent if any."""
        ts = self._now()
        updated = await self._store.transition_status(
            run_id,
            "cancelled",
            expected_statuses=("pending", "running", "waiting"),
            wake_at=None,
            waiting_signal=None,
            completed_at=ts,
            now=ts,
        )
        if updated is None:
            existing = await self._store.get_run(run_id)
            if existing is None:
                raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
            return existing
        try:
            await self._wake_parent(updated)
        finally:
            await self._announce_end(updated)
        return updated

    async def retry(self, run_id: str) -> WorkflowRun:
        """Reset a run back to pending and re-enqueue it, keeping its completed steps.

        Accepts failed and cancelled runs, and stranded ones: a pending or waiting run whose job
        was lost, or a running one whose worker died.
        """
        existing = await self.status(run_id)
        abandoned = existing.is_abandoned(self._now())
        updated = await self._store.transition_status(
            run_id,
            "pending",
            expected_statuses=(
                ("running",) if abandoned else ("failed", "cancelled", "pending", "waiting")
            ),
            lease_token=existing.lease_token if abandoned else None,
            error=None,
            wake_at=None,
            waiting_signal=None,
            completed_at=None,
            now=self._now(),
        )
        if updated is None:
            current = await self.status(run_id)
            if current.status == "running":
                raise WorkflowError(
                    f"Workflow run {run_id!r} can't be retried while another worker is running it."
                )
            raise WorkflowError(
                f"Workflow run {run_id!r} is {current.status!r} and can't be retried."
            )
        await self._enqueue(run_id, workflow_name=updated.name, queue=updated.queue)
        return updated

    async def status(self, run_id: str) -> WorkflowRun:
        """Return the current ``WorkflowRun`` snapshot or raise ``WorkflowNotFoundError``."""
        run = await self._store.get_run(run_id)
        if run is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        return run

    def verify_claim_token(self, token: str) -> ClaimTokenPayload:
        """Verify a signed workflow resume claim token against APP_KEY and current clock."""
        keys = self._claim_sign_keys()
        return verify_claim_token_raw(token, keys, now=self._now())

    async def resume_with_token(self, token: str, payload: Any = None) -> WorkflowRun:
        """Verify ``token``, deliver the bound signal with ``payload``, and return the run."""
        claims = self.verify_claim_token(token)
        await self.signal(claims.run_id, claims.signal_name, payload)
        return await self.status(claims.run_id)

    def _link_sign_keys(self) -> tuple[bytes, ...]:
        return resolve_claim_sign_keys(self._app, self._encrypter, domain=RESUME_LINK_DOMAIN)

    def _resume_url(
        self, run_id: str, signal_name: str, value: Any, expires_at: datetime, *, label: str
    ) -> str:
        urls = getattr(self._app, "urls", None)
        if urls is None or not urls.has("workflow.resume"):
            raise WorkflowError(
                "ctx.resume_url() needs a route: call karu.workflow.resume_routes(r) in one of "
                "your routes functions."
            )
        token = sign_resume_link(
            run_id, signal_name, value, expires_at, self._link_sign_keys(), label=label
        )
        return str(urls.route("workflow.resume", token=token))

    async def check_resume_link(self, token: str) -> ResumeLinkPayload:
        """Return what a resume link delivers, without delivering it.

        Raises ``InvalidClaimTokenError`` for a bad or expired link and ``WorkflowNotFoundError``
        when its run has ended or doesn't exist.
        """
        link = verify_resume_link_raw(token, self._link_sign_keys(), now=self._now())
        if (await self.status(link.run_id)).status in TERMINAL_STATUSES:
            raise WorkflowNotFoundError(f"Workflow run {link.run_id!r} has ended.")
        return link

    async def resume_with_link(self, token: str) -> WorkflowRun:
        """Deliver a resume link's value to its run; raises like ``check_resume_link``."""
        link = await self.check_resume_link(token)
        await self.signal(link.run_id, link.signal_name, link.value)
        return await self.status(link.run_id)

    async def recover(self, *, grace: timedelta = RECOVER_GRACE) -> int:
        """Queue again every run that is overdue by ``grace``; returns how many there were."""
        return await recover_runs(self, grace=grace)

    async def prune(self, *, older_than: timedelta = PRUNE_AFTER) -> int:
        """Delete runs that finished longer than ``older_than`` ago; returns how many."""
        return await prune_runs(self, older_than=older_than)

    async def _announce_end(self, run: WorkflowRun) -> None:
        events = self._events if self._events is not None else getattr(self._app, "events", None)
        await announce_end(events, run, app=self._app)

    async def list_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        """List workflow runs ordered newest-first, optionally filtered by name/status."""
        return await self._store.list_runs(
            workflow_name=workflow_name, status=status, limit=limit, offset=offset
        )

    async def runs(self, filter: RunFilter | None = None) -> list[RunSummary]:
        """Query workflow runs as lightweight ``RunSummary`` snapshots."""
        f = filter if filter is not None else RunFilter()
        items = await self._store.list_runs(
            workflow_name=f.workflow_name,
            status=f.status,
            limit=f.limit,
            offset=f.offset,
        )
        return [RunSummary.from_run(r) for r in items]

    async def history(self, run_id: str) -> list[WorkflowEvent]:
        """Return recorded deterministic replay events for ``run_id``."""
        run = await self._store.get_run(run_id)
        if run is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        return await self._store.list_events(run_id)

    def _seconds_until_free(self, run: WorkflowRun) -> float:
        if run.leased_until is None:
            return 1.0
        return max(1.0, (run.leased_until - self._now()).total_seconds())

    async def _renew_lease(self, run: WorkflowRun) -> bool:
        return run.lease_token is not None and await self._store.renew_lease(
            run.id, run.lease_token, lease_seconds=self._lease_seconds, now=self._now()
        )

    async def _still_holds(self, run: WorkflowRun) -> bool:
        """Whether to go on with ``run``; a store that can't be reached doesn't end the turn."""
        try:
            return await self._renew_lease(run)
        except Exception:
            _logger.exception("Could not renew the lease of workflow run %s.", run.id)
            return True

    async def _renew_until_cancelled(self, run: WorkflowRun) -> None:
        while True:
            await asyncio.sleep(self._lease_seconds / 3)
            if not await self._still_holds(run):
                return

    @contextlib.asynccontextmanager
    async def _holding(self, run: WorkflowRun) -> AsyncGenerator[None]:
        """Keep ``run`` leased for the block, and hand it back if the block is cancelled."""
        renewal = asyncio.create_task(self._renew_until_cancelled(run))
        try:
            yield
        except asyncio.CancelledError:
            # Worker shutdown or job timeout. If this fails too, the lease expires on its own.
            with contextlib.suppress(Exception):
                await self._store.transition_status(
                    run.id,
                    "pending",
                    expected_statuses=("running",),
                    lease_token=run.lease_token,
                    now=self._now(),
                )
            raise
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)

    async def _finish_turn(
        self,
        claimed: WorkflowRun,
        status: WorkflowStatus,
        *,
        result: Any = _UNSET,
        error: str | None = _UNSET,
    ) -> WorkflowRun | None:
        ts = self._now()
        updated = await self._store.transition_status(
            claimed.id,
            status,
            expected_statuses=("running",),
            lease_token=claimed.lease_token,
            result=result,
            error=error,
            wake_at=None,
            waiting_signal=None,
            completed_at=ts,
            now=ts,
        )
        if updated is None:
            return await self._store.get_run(claimed.id)
        try:
            await self._wake_parent(updated)
        finally:
            await self._announce_end(updated)
        return updated

    async def run_once(self, run_id: str) -> WorkflowRun | None:
        """Atomically claim and execute one deterministic turn of ``run_id``.

        Returns the run's current state without executing it when it has ended or another worker
        holds it (``status == "running"``).
        """
        claimed = await self._store.claim_run(
            run_id,
            expected_statuses=("pending", "waiting"),
            lease_seconds=self._lease_seconds,
            now=self._now(),
        )
        if claimed is None:
            current = await self._store.get_run(run_id)
            if current is not None and current.status in TERMINAL_STATUSES:
                # The worker that finished this run may have died before waking its parent.
                await self._wake_parent(current)
            return current
        async with self._holding(claimed):
            return await self._execute_turn(claimed)

    async def _execute_turn(self, claimed: WorkflowRun) -> WorkflowRun | None:
        run_id = claimed.id
        wf_cls = self._registry.get(claimed.name)
        if wf_cls is None:
            return await self._finish_turn(
                claimed,
                "failed",
                error=f"WorkflowError: Workflow {claimed.name!r} is not registered.",
            )

        events = await self._store.list_events(run_id)
        ctx = WorkflowContext(claimed, self, events)

        tracer = self._tracer()
        span_cm: Any = (
            contextlib.nullcontext(None)
            if isinstance(tracer, NoOpTracer)
            else tracer.start_span(
                "workflow.run",
                {
                    "karu.workflow.name": claimed.name,
                    "karu.workflow.run_id": claimed.id,
                },
            )
        )
        async with span_cm as span:
            try:
                wf_instance = wf_cls()
                result = await wf_instance.run(ctx, dict(claimed.payload))
                encode_json_str(result)
            except _SuspendWorkflowError as susp:
                if span is not None:
                    span.set_attribute("karu.workflow.status", "waiting")
                # Queue a long timer before saving the wait: a worker that dies in between then
                # leaves a run that is taken over, not one that sleeps forever.
                early = susp.wake_at is not None and susp.wake_at - self._now() >= QUEUE_TIMER_FIRST
                if early and (await self.status(run_id)).status == "running":  # not cancelled
                    try:
                        await self._enqueue(
                            run_id,
                            workflow_name=claimed.name,
                            queue=claimed.queue,
                            wake_at=susp.wake_at,
                        )
                    except Exception:
                        # Save the wait as already due, so that a retry of this job, a signal or
                        # recover() continues the run. Its real end is in the history.
                        await self._store.transition_status(
                            run_id,
                            "waiting",
                            expected_statuses=("running",),
                            lease_token=claimed.lease_token,
                            wake_at=self._now(),
                            waiting_signal=susp.waiting_signal,
                            now=self._now(),
                        )
                        raise
                updated = await self._store.transition_status(
                    run_id,
                    "waiting",
                    expected_statuses=("running",),
                    lease_token=claimed.lease_token,
                    wake_at=susp.wake_at,
                    waiting_signal=susp.waiting_signal,
                    now=self._now(),
                )
                if updated is None:
                    return await self._store.get_run(run_id)
                requeued_immediately = False
                if susp.waiting_signal is not None and await self._store.has_pending_signal(
                    run_id, susp.waiting_signal
                ):
                    await self._enqueue(run_id, workflow_name=claimed.name, queue=claimed.queue)
                    requeued_immediately = True
                if susp.waiting_child_id is not None:
                    child_run = await self._store.get_run(susp.waiting_child_id)
                    if child_run is not None and child_run.status in TERMINAL_STATUSES:
                        await self._enqueue(run_id, workflow_name=claimed.name, queue=claimed.queue)
                        requeued_immediately = True
                if susp.wake_at is not None and not early and not requeued_immediately:
                    await self._enqueue(
                        run_id,
                        workflow_name=claimed.name,
                        queue=claimed.queue,
                        wake_at=susp.wake_at,
                    )
                return updated
            except _TurnLostError:
                return await self._store.get_run(run_id)
            except WorkflowCancelledError as exc:
                if span is not None:
                    span.set_attribute("karu.workflow.status", "cancelled")
                return await self._finish_turn(claimed, "cancelled", error=str(exc) or None)
            except Exception as exc:
                if span is not None:
                    span.set_attribute("karu.workflow.status", "failed")
                    span.record_exception(exc)
                return await self._finish_turn(
                    claimed, "failed", error=f"{type(exc).__name__}: {exc}"
                )

            if span is not None:
                span.set_attribute("karu.workflow.status", "completed")
            return await self._finish_turn(claimed, "completed", result=result, error=None)
