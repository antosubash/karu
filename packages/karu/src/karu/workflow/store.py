"""WorkflowStore protocol and pure-stdlib MemoryWorkflowStore."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
from karu.workflow.store_db import (
    DatabaseWorkflowStore,
    create_workflow_tables,
    workflows_migration,
)
from karu.workflow.types import (
    _UNSET,
    TERMINAL_STATUSES,
    WorkflowError,
    WorkflowEvent,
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

    async def claim_run(
        self,
        run_id: str,
        *,
        expected_statuses: Sequence[WorkflowStatus] = ("pending", "waiting"),
        now: datetime | None = None,
    ) -> WorkflowRun | None: ...

    async def record_event(
        self,
        run_id: str,
        kind: str,
        key: str,
        payload: Any,
        *,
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

    async def consume_signal(self, run_id: str, name: str) -> tuple[bool, Any]: ...

    async def drain_signals(self, run_id: str, name: str) -> list[Any]: ...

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

    async def claim_run(
        self,
        run_id: str,
        *,
        expected_statuses: Sequence[WorkflowStatus] = ("pending", "waiting"),
        now: datetime | None = None,
    ) -> WorkflowRun | None:
        return await self._apply_status_update(
            run_id,
            "running",
            expected_statuses=expected_statuses,
            wake_at=None,
            waiting_signal=None,
            now=now,
        )

    async def record_event(
        self,
        run_id: str,
        kind: str,
        key: str,
        payload: Any,
        *,
        now: datetime | None = None,
    ) -> WorkflowEvent:
        ts = self._now(now)
        encoded = encode_json_str(payload)
        idx_key = (run_id, kind, key)
        async with self._lock:
            if run_id not in self._runs:
                raise WorkflowNotFoundError(f"Workflow run {run_id!r} not found.")
            existing = self._event_index.get(idx_key)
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
            self._event_index[idx_key] = event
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

    async def consume_signal(self, run_id: str, name: str) -> tuple[bool, Any]:
        async with self._lock:
            q = self._signals.get((run_id, name))
            if not q:
                return False, None
            raw = q.popleft()
            if not q:
                self._signals.pop((run_id, name), None)
        return True, decode_json(raw)

    async def drain_signals(self, run_id: str, name: str) -> list[Any]:
        async with self._lock:
            q = self._signals.pop((run_id, name), None)
            if not q:
                return []
            raws = list(q)
        return [decode_json(raw) for raw in raws]

    async def has_pending_signal(self, run_id: str, name: str) -> bool:
        async with self._lock:
            return bool(self._signals.get((run_id, name)))

    async def _apply_status_update(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus] | None,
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
            )
            self._runs[run_id] = updated
            return updated

    async def transition_status(
        self,
        run_id: str,
        status: WorkflowStatus,
        *,
        expected_statuses: Sequence[WorkflowStatus],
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
