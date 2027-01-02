"""Per-App WorkflowManager: starts, runs, signals and queries durable workflow runs."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from karu._internal.clock import ensure_utc
from karu._internal.protocols import Clock
from karu.tracing.context import active_tracer, resolve_app_tracer
from karu.workflow.events import announce_end, once_committed
from karu.workflow.job import RunWorkflowJob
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
from karu.workflow.turn import run_turn
from karu.workflow.types import (
    DEFAULT_LEASE_SECONDS,
    TERMINAL_STATUSES,
    RunFilter,
    RunSummary,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    clean_name,
    clean_queue_name,
    clean_signal_name,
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
            if isinstance(q, str) and q.strip():
                return q.strip()
        return self._default_queue

    def _queue(self) -> Any:
        return None if self._queue_resolver is None else self._queue_resolver()

    def _can_delay_jobs(self) -> bool:
        queue_mgr = self._queue()
        return queue_mgr is not None and not queue_mgr.runs_inline()

    async def _enqueue(
        self,
        run_id: str,
        *,
        workflow_name: str,
        queue: str | None = None,
        wake_at: datetime | None = None,
        child_ended: bool = False,
    ) -> None:
        queue_mgr = self._queue()
        if queue_mgr is None:
            return
        delay = None if wake_at is None else max(0.0, (wake_at - self._now()).total_seconds())
        if delay and not self._can_delay_jobs():
            _logger.warning(
                "Workflow run %s has to continue at %s, but the queue driver can't delay jobs. "
                "Set QUEUE_DRIVER to one that can, or run workflow:recover after that time.",
                run_id,
                wake_at,
            )
            return
        if not queue_mgr.registry.is_registered(RunWorkflowJob.__karu_job_name__):
            queue_mgr.register_job(RunWorkflowJob)
        await queue_mgr.dispatch(
            RunWorkflowJob(run_id, None if wake_at is None else wake_at.isoformat(), child_ended),
            queue=self._queue_for(workflow_name, queue),
            delay=delay,
        )

    async def _wake_if_waiting(self, run_id: str, *, signal: str | None = None) -> None:
        """Queue a turn for a run that waits for ``signal``, or else for a child that has ended.

        Looks at the run once an open transaction commits. Before that, the turn that is just
        about to wait could not see what it waits for, and nothing would wake it later.
        """

        async def _wake() -> None:
            try:
                await _look()
            except Exception:
                if signal is None:
                    raise  # the job that the child ran in is repeated
                _logger.exception("Could not wake workflow run %s for signal %r.", run_id, signal)

        async def _look() -> None:
            run = await self._store.get_run(run_id)
            if run is None or run.status != "waiting":
                return
            if signal is None or run.waiting_signal in (None, signal):
                await self._enqueue(
                    run.id, workflow_name=run.name, queue=run.queue, child_ended=signal is None
                )

        await once_committed(_wake)

    async def _wake_parent(self, run: WorkflowRun) -> None:
        if run.parent_run_id:
            await self._wake_if_waiting(run.parent_run_id)

    async def start(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        run_id: str | None = None,
        queue: str | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        """Create a new workflow run and dispatch its initial turn onto the queue.

        Once the run is saved, a queue that is down is only logged, because starting it again
        would run it twice. ``workflow:recover`` then queues it.
        """
        rid = clean_name(run_id, label="run id", limit=64) if run_id else uuid.uuid4().hex
        run = await self._create_run(
            workflow_cls_or_name, payload, run_id=rid, queue=queue, parent_run_id=parent_run_id
        )

        async def _queue() -> None:
            try:
                await self._enqueue(rid, workflow_name=run.name, queue=run.queue)
            except Exception:
                _logger.exception("Could not queue workflow run %s yet.", rid)

        await once_committed(_queue)
        return rid

    async def _create_run(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None,
        *,
        run_id: str,
        queue: str | None,
        parent_run_id: str | None,
    ) -> WorkflowRun:
        name, _wf_cls = self._resolve_workflow(workflow_cls_or_name)
        return await self._store.create_run(
            run_id=run_id,
            name=name,
            payload=dict(payload) if payload is not None else {},
            parent_run_id=parent_run_id,
            queue=clean_queue_name(queue),
            now=self._now(),
        )

    async def _create_child(
        self,
        workflow_cls_or_name: type[Any] | str,
        payload: Mapping[str, Any] | None,
        *,
        run_id: str,
        parent_run_id: str,
        queue: str | None,
    ) -> None:
        """Create a child under its fixed id, unless a turn that died halfway already did."""
        if await self._store.get_run(run_id) is None:
            await self._create_run(
                workflow_cls_or_name,
                payload,
                run_id=run_id,
                queue=queue,
                parent_run_id=parent_run_id,
            )

    async def signal(self, run_id: str, name: str, payload: Any = None) -> None:
        """Deliver an external signal to ``run_id`` and wake it if waiting.

        Once the signal is saved, a queue that is down is only logged: sending it again would
        deliver it twice. ``workflow:recover`` then wakes the run.
        """
        sig_name = clean_signal_name(name)
        await self._store.record_signal(run_id, sig_name, payload, now=self._now())
        await self._wake_if_waiting(run_id, signal=sig_name)

    async def cancel(self, run_id: str, reason: str | None = None) -> WorkflowRun:
        """Cancel a non-terminal workflow run and notify its parent if any."""
        ts = self._now()
        updated = await self._store.transition_status(
            run_id,
            "cancelled",
            expected_statuses=("pending", "running", "waiting"),
            error=reason,
            wake_at=None,
            waiting_signal=None,
            completed_at=ts,
            now=ts,
        )
        if updated is None:
            existing = await self._store.get_run(run_id)
            if existing is None:
                raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
            await self._wake_parent(existing)  # in case the first call failed to
            return existing
        await self._after_end(updated)
        return updated

    async def retry(self, run_id: str) -> WorkflowRun:
        """Reset a run back to pending and re-enqueue it, keeping its completed steps.

        Accepts failed and cancelled runs, and stranded ones: a pending or waiting run whose job
        was lost, or a running one whose worker died. The step, wait or child that ended the run
        is tried again. Failures that the workflow handled stay as they are.
        """
        existing = await self.status(run_id)
        if existing.is_held(self._now()):
            busy = "running it" if existing.status == "running" else "finishing its active step"
            raise WorkflowError(
                f"Workflow run {run_id!r} can't be retried while a worker is {busy}."
            )
        if existing.status == "completed":
            raise WorkflowError(f"Workflow run {run_id!r} is 'completed' and can't be retried.")
        if existing.status in ("failed", "cancelled"):
            # Makes the next turn undo the failures that ended the turn under this lease. A run
            # that was cancelled while it waited has none.
            key = existing.lease_token or uuid.uuid4().hex
            await self._store.record_event(run_id, "retried", key, None, now=self._now())
        updated = await self._store.transition_status(
            run_id,
            "pending",
            expected_statuses=(
                ("pending", "waiting")
                if existing.status in ("pending", "waiting")
                else (existing.status,)
            ),
            lease_token=existing.lease_token,
            error=None,
            wake_at=None,
            waiting_signal=None,
            completed_at=None,
            now=self._now(),
        )
        if updated is None:
            raise WorkflowError(
                f"Workflow run {run_id!r} changed while it was being retried. Try again."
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
        return await self._run_to_resume(claims.run_id)

    async def _run_to_resume(self, run_id: str) -> WorkflowRun:
        return await self.status(run_id)  # a fake knows only the runs that it started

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
        if (await self._run_to_resume(link.run_id)).status in TERMINAL_STATUSES:
            raise WorkflowNotFoundError(f"Workflow run {link.run_id!r} has ended.")
        return link

    async def resume_with_link(self, token: str) -> WorkflowRun:
        """Deliver a resume link's value to its run; raises like ``check_resume_link``."""
        link = await self.check_resume_link(token)
        await self.signal(link.run_id, link.signal_name, link.value)
        return await self._run_to_resume(link.run_id)

    async def recover(self, *, grace: timedelta = RECOVER_GRACE) -> int:
        """Queue again every run that is overdue by ``grace``; returns how many there were."""
        return await recover_runs(self, grace=grace)

    async def prune(self, *, older_than: timedelta = PRUNE_AFTER) -> int:
        """Delete runs that finished longer than ``older_than`` ago; returns how many."""
        return await prune_runs(self, older_than=older_than)

    async def _after_end(self, run: WorkflowRun) -> None:
        events = self._events if self._events is not None else getattr(self._app, "events", None)

        async def _tell() -> None:
            try:
                await self._wake_parent(run)
            finally:
                await announce_end(events, run, app=self._app)

        await once_committed(_tell)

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

    async def count_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        updated_since: datetime | None = None,
    ) -> int:
        """Count workflow runs, optionally by name, status and the time of their last change.

        A time without a zone is in UTC.
        """
        since = None if updated_since is None else ensure_utc(updated_since)
        return await self._store.count_runs(
            workflow_name=workflow_name, status=status, updated_since=since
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

    async def _renew_lease(
        self, run: WorkflowRun, *, seconds: float | None = None
    ) -> WorkflowStatus | None:
        if run.lease_token is None:
            return None
        return await self._store.renew_lease(
            run.id,
            run.lease_token,
            lease_seconds=self._lease_seconds if seconds is None else seconds,
            now=self._now(),
        )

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
        return await run_turn(self, claimed)
