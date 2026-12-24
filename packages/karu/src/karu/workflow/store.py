"""WorkflowStore protocol and pure-stdlib MemoryWorkflowStore."""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.workflow.store_db import DatabaseWorkflowStore
from karu.workflow.store_schema import create_workflow_tables, workflows_migration
from karu.workflow.types import (
    _UNSET,
    ACTIVE_STATUSES,
    DEFAULT_LEASE_SECONDS,
    TERMINAL_STATUSES,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStatus,
    resolve_now,
)

__all__ = [
    "DatabaseWorkflowStore",
    "MemoryWorkflowStore",
    "WorkflowStore",
    "create_workflow_tables",
    "workflows_migration",
]


@runtime_checkable
class WorkflowStore(Protocol):
    """Durable persistence contract for workflow runs, replay history, and signals."""

    async def create_run(
        self,
        *,
        run_id: str,
        name: str,
        payload: Mapping[str, Any],
        parent_run_id: str | None = None,
        queue: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowRun: ...

    async def get_run(self, run_id: str) -> WorkflowRun | None: ...

    async def list_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRun]: ...

    async def list_stranded(
        self, *, overdue_since: datetime, limit: int = 1000
    ) -> list[WorkflowRun]:
        """List runs that should have continued by ``overdue_since``, longest untouched first.

        These are pending runs, running ones whose lease expired, and waiting ones whose timer is
        due, whose signal has arrived, or whose children have all finished. Runs updated after
        ``overdue_since`` are left out.
        """
        ...

    async def prune_runs(self, *, finished_before: datetime) -> int:
        """Delete runs that ended by ``finished_before``, with their history and signals.

        Keeps a run whose parent is still stored. Returns the number of deleted runs.
        """
        ...

    async def claim_run(
        self,
        run_id: str,
        *,
        expected_statuses: Sequence[WorkflowStatus] = ("pending", "waiting"),
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        """Atomically mark a run running under a fresh ``lease_token``, or return ``None``.

        Claims a run in one of ``expected_statuses``, and a running one whose lease has expired
        because its worker died.
        """
        ...

    async def renew_lease(
        self,
        run_id: str,
        lease_token: str,
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        """Extend the lease; ``False`` when ``lease_token`` no longer holds the run."""
        ...

    async def record_event(
        self,
        run_id: str,
        kind: str,
        key: str,
        payload: Any,
        *,
        lease_token: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowEvent: ...

    async def list_events(self, run_id: str) -> list[WorkflowEvent]: ...

    async def record_signal(
        self,
        run_id: str,
        name: str,
        payload: Any = None,
        *,
        now: datetime | None = None,
    ) -> None: ...

    async def consume_signal(
        self,
        run_id: str,
        name: str,
        *,
        event_key: str | None = None,
        lease_token: str | None = None,
    ) -> tuple[bool, Any]:
        """Take the oldest unread signal, if any.

        With ``event_key``, its ``signal`` history event is recorded atomically, so a worker that
        dies cannot take a signal without leaving a trace of it.
        """
        ...

    async def drain_signals(
        self,
        run_id: str,
        name: str,
        *,
        event_key: str | None = None,
        lease_token: str | None = None,
    ) -> list[Any]:
        """Take every unread signal, oldest first.

        With ``event_key``, the batch (even an empty one) is recorded atomically as a
        ``signal_drain`` history event, for the same reason as in ``consume_signal``.
        """
        ...

    async def has_pending_signal(self, run_id: str, name: str) -> bool: ...

    async def update_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun: ...

    async def transition_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus],
        lease_token: str | None = None,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun | None: ...


class MemoryWorkflowStore:
    """Pure-stdlib, per-instance in-memory WorkflowStore guarded by an asyncio.Lock."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock
        self._lock = asyncio.Lock()
        self._runs: dict[str, WorkflowRun] = {}
        self._events: dict[str, list[WorkflowEvent]] = {}
        self._event_index: dict[tuple[str, str, str], WorkflowEvent] = {}
        self._signals: dict[tuple[str, str], deque[str]] = {}
        self._seq = 0

    def _now(self, override: datetime | None = None) -> datetime:
        return resolve_now(self._clock, override)

    async def create_run(
        self,
        *,
        run_id: str,
        name: str,
        payload: Mapping[str, Any],
        parent_run_id: str | None = None,
        queue: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowRun:
        ts = self._now(now)
        payload_copy = decode_json(encode_json_str(dict(payload)))
        cleaned_queue = queue.strip() if isinstance(queue, str) and queue.strip() else None
        async with self._lock:
            if run_id in self._runs:
                raise WorkflowError(f"Workflow run {run_id!r} already exists.")
            run = WorkflowRun(
                id=run_id,
                name=name,
                status="pending",
                payload=payload_copy,
                parent_run_id=parent_run_id,
                created_at=ts,
                updated_at=ts,
                queue=cleaned_queue,
            )
            self._runs[run_id] = run
            self._events[run_id] = []
            return run

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        async with self._lock:
            return self._runs.get(run_id)

    async def list_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        cap = max(0, int(limit))
        skip = max(0, int(offset))
        async with self._lock:
            items = list(self._runs.values())
        if workflow_name is not None:
            items = [r for r in items if r.name == workflow_name]
        if status is not None:
            items = [r for r in items if r.status == status]
        items.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return items[skip : skip + cap]

    async def list_stranded(
        self, *, overdue_since: datetime, limit: int = 1000
    ) -> list[WorkflowRun]:
        async with self._lock:
            busy_parents = {
                r.parent_run_id for r in self._runs.values() if r.status in ACTIVE_STATUSES
            }

            def _stranded(run: WorkflowRun) -> bool:
                if run.updated_at > overdue_since:
                    return False
                if run.status != "waiting":
                    return run.status == "pending" or run.is_abandoned(overdue_since)
                if run.wake_at is None and run.waiting_signal is None:
                    return run.id not in busy_parents
                if run.wake_at is not None and run.wake_at <= overdue_since:
                    return True
                return bool(self._signals.get((run.id, run.waiting_signal or "")))

            found = [r for r in self._runs.values() if _stranded(r)]
        found.sort(key=lambda r: (r.updated_at, r.id))
        return found[: max(0, int(limit))]

    async def prune_runs(self, *, finished_before: datetime) -> int:
        removed: set[str] = set()
        async with self._lock:
            # Each pass frees the children of the runs that the pass before it deleted.
            while ids := [
                r.id
                for r in self._runs.values()
                if r.status in TERMINAL_STATUSES
                and r.completed_at is not None
                and r.completed_at <= finished_before
                and r.parent_run_id not in self._runs
            ]:
                for run_id in ids:
                    del self._runs[run_id]
                    self._events.pop(run_id, None)
                removed.update(ids)
            if removed:
                self._event_index = {
                    k: v for k, v in self._event_index.items() if k[0] not in removed
                }
                self._signals = {k: v for k, v in self._signals.items() if k[0] not in removed}
        return len(removed)

    async def claim_run(
        self,
        run_id: str,
        *,
        expected_statuses: Sequence[WorkflowStatus] = ("pending", "waiting"),
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        ts = self._now(now)
        async with self._lock:
            run = self._runs.get(run_id)
            if run is None or not (run.status in expected_statuses or run.is_abandoned(ts)):
                return None
            claimed = replace(
                run,
                status="running",
                wake_at=None,
                waiting_signal=None,
                lease_token=uuid.uuid4().hex,
                leased_until=ts + timedelta(seconds=lease_seconds),
                updated_at=ts,
            )
            self._runs[run_id] = claimed
            return claimed

    async def renew_lease(
        self,
        run_id: str,
        lease_token: str,
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> bool:
        until = self._now(now) + timedelta(seconds=lease_seconds)
        async with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.lease_token != lease_token:
                return False
            self._runs[run_id] = replace(run, leased_until=until)
            return True

    async def record_event(
        self,
        run_id: str,
        kind: str,
        key: str,
        payload: Any,
        *,
        lease_token: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowEvent:
        ts = self._now(now)
        encoded = encode_json_str(payload)
        async with self._lock:
            self._check_lease(run_id, lease_token)
            return self._append_event(run_id, kind, key, encoded, ts)

    def _check_lease(self, run_id: str, lease_token: str | None) -> None:
        run = self._runs.get(run_id)
        if run is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        if lease_token is not None and run.lease_token != lease_token:
            raise WorkflowLeaseLostError(f"Another worker took over workflow run {run_id!r}.")

    def _append_event(
        self, run_id: str, kind: str, key: str, encoded: str, ts: datetime
    ) -> WorkflowEvent:
        existing = self._event_index.get((run_id, kind, key))
        if existing is not None:
            return existing
        self._seq += 1
        event = WorkflowEvent(
            seq=self._seq,
            run_id=run_id,
            kind=kind,
            key=key,
            payload_json=encoded,
            created_at=ts,
        )
        self._event_index[(run_id, kind, key)] = event
        self._events.setdefault(run_id, []).append(event)
        return event

    async def list_events(self, run_id: str) -> list[WorkflowEvent]:
        async with self._lock:
            return list(self._events.get(run_id, ()))

    async def record_signal(
        self,
        run_id: str,
        name: str,
        payload: Any = None,
        *,
        now: datetime | None = None,
    ) -> None:
        _ = now
        encoded = encode_json_str(payload)
        async with self._lock:
            if run_id not in self._runs:
                raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
            self._signals.setdefault((run_id, name), deque()).append(encoded)

    async def consume_signal(
        self,
        run_id: str,
        name: str,
        *,
        event_key: str | None = None,
        lease_token: str | None = None,
    ) -> tuple[bool, Any]:
        async with self._lock:
            self._check_lease(run_id, lease_token)
            q = self._signals.get((run_id, name))
            if not q:
                return False, None
            raw = q.popleft()
            if not q:
                self._signals.pop((run_id, name), None)
            payload = decode_json(raw)
            if event_key is not None:
                encoded = encode_json_str({"timed_out": False, "payload": payload})
                self._append_event(run_id, "signal", event_key, encoded, self._now())
        return True, payload

    async def drain_signals(
        self,
        run_id: str,
        name: str,
        *,
        event_key: str | None = None,
        lease_token: str | None = None,
    ) -> list[Any]:
        async with self._lock:
            self._check_lease(run_id, lease_token)
            items = [decode_json(raw) for raw in self._signals.pop((run_id, name), ())]
            if event_key is not None:
                encoded = encode_json_str(items)
                self._append_event(run_id, "signal_drain", event_key, encoded, self._now())
        return items

    async def has_pending_signal(self, run_id: str, name: str) -> bool:
        async with self._lock:
            return bool(self._signals.get((run_id, name)))

    async def _apply_status_update(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus] | None,
        lease_token: str | None = None,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        allowed = frozenset(expected_statuses) if expected_statuses is not None else None
        if allowed is not None and not allowed:
            return None
        ts = self._now(now)
        encoded_result = _UNSET if result is _UNSET else decode_json(encode_json_str(result))
        async with self._lock:
            run = self._runs.get(run_id)
            if run is None or (allowed is not None and run.status not in allowed):
                return None
            if lease_token is not None and run.lease_token != lease_token:
                return None
            new_completed = run.completed_at
            if completed_at is not _UNSET:
                new_completed = completed_at
            elif status in TERMINAL_STATUSES:
                new_completed = ts
            updated = replace(
                run,
                status=status,
                result=run.result if encoded_result is _UNSET else encoded_result,
                error=run.error if error is _UNSET else error,
                wake_at=run.wake_at if wake_at is _UNSET else wake_at,
                waiting_signal=run.waiting_signal if waiting_signal is _UNSET else waiting_signal,
                updated_at=ts,
                completed_at=new_completed,
                # A finished or cancelled run keeps its token, so a step still in flight can save
                # its result; one that is up for grabs again does not.
                lease_token=None if status in ("pending", "waiting") else run.lease_token,
                leased_until=run.leased_until if status == "running" else None,
            )
            self._runs[run_id] = updated
            return updated

    async def transition_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus],
        lease_token: str | None = None,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        return await self._apply_status_update(
            run_id,
            status,
            expected_statuses=expected_statuses,
            lease_token=lease_token,
            result=result,
            error=error,
            wake_at=wake_at,
            waiting_signal=waiting_signal,
            completed_at=completed_at,
            now=now,
        )

    async def update_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        result: Any = _UNSET,
        error: str | None = _UNSET,
        wake_at: datetime | None = _UNSET,
        waiting_signal: str | None = _UNSET,
        completed_at: datetime | None = _UNSET,
        now: datetime | None = None,
    ) -> WorkflowRun:
        updated = await self._apply_status_update(
            run_id,
            status,
            expected_statuses=None,
            result=result,
            error=error,
            wake_at=wake_at,
            waiting_signal=waiting_signal,
            completed_at=completed_at,
            now=now,
        )
        if updated is None:
            raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
        return updated
