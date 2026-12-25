"""Scheduler lifecycle events and the per-run outcome report."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karu.schedule.schedule import ScheduledTask

__all__ = [
    "ScheduleRunReport",
    "ScheduledTaskFailed",
    "ScheduledTaskFinished",
    "ScheduledTaskSkipped",
    "ScheduledTaskStarting",
    "TaskOutcome",
]

SKIP_ONE_SERVER = "already ran on another server (on_one_server)"
SKIP_OVERLAPPING = "previous run still in progress (without_overlapping)"


@dataclass(frozen=True, slots=True)
class ScheduledTaskStarting:
    """Dispatched immediately before a scheduled task runs."""

    task: ScheduledTask
    started_at: datetime
    by_hand: bool = False
    """Whether ``run_task()`` runs it, and not the schedule."""


@dataclass(frozen=True, slots=True)
class ScheduledTaskFinished:
    """Dispatched after a scheduled task completes without raising."""

    task: ScheduledTask
    duration_ms: float
    started_at: datetime
    """The same as in the ``ScheduledTaskStarting`` of this run."""

    by_hand: bool = False


@dataclass(frozen=True, slots=True)
class ScheduledTaskFailed:
    """Dispatched when a scheduled task raises an exception."""

    task: ScheduledTask
    error: BaseException
    duration_ms: float
    started_at: datetime
    by_hand: bool = False


@dataclass(frozen=True, slots=True)
class ScheduledTaskSkipped:
    """Dispatched when a due task is skipped by ``on_one_server``/``without_overlapping``."""

    task: ScheduledTask
    reason: str
    by_hand: bool = False


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    """One due task's result in a :class:`ScheduleRunReport`."""

    name: str
    status: str  # "done" | "failed" | "skipped"
    duration_ms: float = 0.0
    error: BaseException | None = None
    reason: str = ""


@dataclass(slots=True)
class ScheduleRunReport:
    """What one ``run_due`` pass did: every due task as done, failed, or skipped."""

    outcomes: list[TaskOutcome] = field(default_factory=list)

    def _names(self, status: str) -> list[str]:
        return [o.name for o in self.outcomes if o.status == status]

    @property
    def ran(self) -> list[str]:
        return self._names("done")

    @property
    def failed(self) -> list[str]:
        return self._names("failed")

    @property
    def skipped(self) -> list[str]:
        return self._names("skipped")

    @property
    def ok(self) -> bool:
        return not self.failed
