"""The WorkflowStore protocol, and one place to import every store from."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from karu.workflow.store_db import DatabaseWorkflowStore
from karu.workflow.store_memory import MemoryWorkflowStore
from karu.workflow.store_schema import create_workflow_tables, workflows_migration
from karu.workflow.types import (
    _UNSET,
    DEFAULT_LEASE_SECONDS,
    WorkflowEvent,
    WorkflowRun,
    WorkflowStatus,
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

    async def count_runs(
        self,
        *,
        workflow_name: str | None = None,
        status: WorkflowStatus | None = None,
        updated_since: datetime | None = None,
    ) -> int:
        """Count the runs that match, those updated at ``updated_since`` included."""
        ...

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
    ) -> WorkflowStatus | None:
        """Extend a lease and return the run's status, or ``None`` if the lease was lost.

        A run that was cancelled stays leased while its worker finishes the active step.
        """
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
        dies cannot take a signal without leaving a trace of it. If that event exists already, its
        payload is returned and no other signal is taken.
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
        ``signal_drain`` history event, which works as in ``consume_signal``.
        """
        ...

    async def has_pending_signal(self, run_id: str, name: str) -> bool: ...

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
        """Atomically move a run in one of ``expected_statuses`` to ``status``, or return ``None``.

        With ``lease_token``, only while that lease holds the run. Fields left out keep their value.
        A run that becomes pending or waiting gives up its lease. One that ended keeps its token,
        so that a step still in flight can save its result, and if cancelled ``leased_until`` too.
        """
        ...
