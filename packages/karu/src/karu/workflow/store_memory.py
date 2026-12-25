"""A WorkflowStore that keeps runs in this process, for tests."""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu._internal.protocols import Clock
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

__all__ = ["MemoryWorkflowStore"]


def _copy(run: WorkflowRun) -> WorkflowRun:
    """Keep changes to a returned payload or result out of the store, as in a database."""
    return replace(run, payload=deepcopy(run.payload), result=deepcopy(run.result))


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
            return _copy(run)

    async def get_run(self, run_id: str) -> WorkflowRun | None:
        async with self._lock:
            run = self._runs.get(run_id)
        return None if run is None else _copy(run)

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
        items = await self._matching(workflow_name, status)
        items.sort(key=lambda r: (r.created_at, r.id), reverse=True)
        return [_copy(r) for r in items[skip : skip + cap]]

    async def count_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        updated_since: datetime | None = None,
    ) -> int:
        items = await self._matching(workflow_name, status)
        return sum(updated_since is None or run.updated_at >= updated_since for run in items)

    async def _matching(
        self, workflow_name: str | None, status: WorkflowStatus | None
    ) -> list[WorkflowRun]:
        async with self._lock:
            return [
                run
                for run in self._runs.values()
                if workflow_name in (None, run.name) and status in (None, run.status)
            ]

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
        return [_copy(r) for r in found[: max(0, int(limit))]]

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
            return _copy(claimed)

    async def renew_lease(
        self,
        run_id: str,
        lease_token: str,
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        now: datetime | None = None,
    ) -> WorkflowStatus | None:
        until = self._now(now) + timedelta(seconds=lease_seconds)
        async with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.lease_token != lease_token:
                return None
            if run.status not in ("running", "cancelled"):
                return None
            self._runs[run_id] = replace(run, leased_until=until)
            return run.status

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
            read = self._event_index.get((run_id, "signal", event_key or ""))
            if read is not None:
                return True, read.decode_payload()["payload"]
            q = self._signals.get((run_id, name))
            if not q:
                return False, None
            raw = q.popleft()
            if not q:
                self._signals.pop((run_id, name), None)
            payload = decode_json(raw)
            if event_key is not None:
                encoded = encode_json_str({"payload": payload})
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
            read = self._event_index.get((run_id, "signal_drain", event_key or ""))
            if read is not None:
                return list(read.decode_payload())
            items = [decode_json(raw) for raw in self._signals.pop((run_id, name), ())]
            if event_key is not None:
                encoded = encode_json_str(items)
                self._append_event(run_id, "signal_drain", event_key, encoded, self._now())
        return items

    async def has_pending_signal(self, run_id: str, name: str) -> bool:
        async with self._lock:
            return bool(self._signals.get((run_id, name)))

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
        ts = self._now(now)
        encoded_result = _UNSET if result is _UNSET else decode_json(encode_json_str(result))
        async with self._lock:
            run = self._runs.get(run_id)
            if run is None or run.status not in expected_statuses:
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
                leased_until=run.leased_until if status in ("running", "cancelled") else None,
            )
            self._runs[run_id] = updated
            return _copy(updated)
