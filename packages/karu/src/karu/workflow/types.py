"""Core types, exceptions, and base classes for Karu durable replayable workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal, NoReturn

from karu import dates as karu_date
from karu._internal.errors import KaruError
from karu._internal.json import decode_json
from karu._internal.protocols import Clock

if TYPE_CHECKING:
    from karu.workflow.engine import WorkflowContext

__all__ = [
    "ACTIVE_STATUSES",
    "DEFAULT_LEASE_SECONDS",
    "TERMINAL_STATUSES",
    "FatalStepError",
    "InvalidClaimTokenError",
    "RunFilter",
    "RunSummary",
    "StepFailedError",
    "Workflow",
    "WorkflowCancelledError",
    "WorkflowError",
    "WorkflowEvent",
    "WorkflowLeaseLostError",
    "WorkflowNotFoundError",
    "WorkflowRun",
    "WorkflowStatus",
    "WorkflowTimeoutError",
    "clean_name",
    "clean_signal_name",
    "error_text",
    "fatal",
    "workflow_name_of",
]

type WorkflowStatus = Literal[
    "pending",
    "running",
    "waiting",
    "completed",
    "failed",
    "cancelled",
]

ACTIVE_STATUSES: frozenset[str] = frozenset({"pending", "running", "waiting"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})
#: How long a claimed run belongs to one worker unless that worker renews its lease.
DEFAULT_LEASE_SECONDS = 60.0
#: The longest signal name and history key that fit their database columns.
MAX_KEY_LENGTH = 255
_UNSET: Any = object()


def resolve_now(clock: Clock | None, override: datetime | None = None) -> datetime:
    """Return ``override`` if provided, else ``clock.now()``, else ``karu.dates.now()``."""
    if override is not None:
        return override
    if clock is not None:
        return clock.now()
    return karu_date.now()


def validate_workflow_class(
    workflow_cls: Any, *, context: str = "Workflow registration"
) -> type[Any]:
    """Validate that ``workflow_cls`` is a class implementing ``run()``."""
    if not isinstance(workflow_cls, type) or not callable(getattr(workflow_cls, "run", None)):
        raise TypeError(
            f"{context} expects a Workflow class implementing async def run(), "
            f"got {workflow_cls!r}."
        )
    clean_queue_name(getattr(workflow_cls, "queue", None))
    return workflow_cls


class WorkflowError(KaruError):
    """Base exception for Karu durable workflow errors."""

    #: The ``(kind, key)`` of each history event that ``retry()`` undoes if this ends the run.
    _undoes: tuple[tuple[str, str], ...] = ()


class WorkflowCancelledError(WorkflowError):
    """Raised when a workflow run or child workflow is cancelled."""


class WorkflowTimeoutError(WorkflowError):
    """Raised when waiting for a workflow signal exceeds its timeout."""


class WorkflowNotFoundError(WorkflowError):
    """Raised when a requested workflow run ID does not exist."""


class FatalStepError(WorkflowError):
    """Raised inside a workflow step to abort immediately without retrying remaining tries."""


class StepFailedError(WorkflowError):
    """Raised by a step or parallel branch that failed for good.

    Every later turn raises it again without running the step, so a workflow that handles it takes
    the same path each time. ``__cause__`` is the original exception, but only in the turn in which
    the step failed: decide on ``step``, ``error`` and ``fatal`` instead.
    """

    def __init__(self, step: str, error: str, *, fatal: bool = False) -> None:
        self.step = step
        self.error = error
        self.fatal = fatal
        super().__init__(f"Workflow step {step!r} failed: {error}")


class InvalidClaimTokenError(WorkflowError):
    """Raised when a workflow resume claim token is malformed, tampered, or expired."""


def _storable(text: str) -> str:
    """Replace what a database can't store: PostgreSQL refuses NUL, and UTF-8 lone surrogates."""
    return text.encode("utf-8", "replace").decode("utf-8").replace("\x00", "?")


def clean_name(name: str, *, label: str, limit: int | None = None) -> str:
    """Return ``name`` without surrounding spaces, refusing an empty or unstorable one.

    ``limit`` is the length of its database column. An old SQLite table would accept a longer one.
    """
    cleaned = name.strip()
    if not cleaned:
        raise ValueError(f"Workflow {label} must be a non-empty string.")
    if _storable(cleaned) != cleaned:
        raise ValueError(f"Workflow {label} {cleaned!r} holds a character that can't be stored.")
    if limit is not None and len(cleaned) > limit:
        raise ValueError(f"Workflow {label} is longer than {limit} characters.")
    return cleaned


def clean_signal_name(name: str) -> str:
    return clean_name(name, label="signal name", limit=MAX_KEY_LENGTH)


def clean_queue_name(queue: str | None) -> str | None:
    if queue is None or not queue.strip():
        return None
    return clean_name(queue, label="queue name", limit=128)


def error_text(exc: BaseException) -> str:
    """Describe ``exc`` in text that every database can store."""
    named = isinstance(exc, (StepFailedError, WorkflowCancelledError, _ScopeClosedError))
    text = str(exc) if named else f"{type(exc).__name__}: {exc}"
    if isinstance(exc, BaseExceptionGroup):
        inner = [error_text(e) for e in exc.exceptions if not isinstance(e, _TurnEndedError)]
        text = f"{text}: {'; '.join(inner)}"
    return _storable(text)


def fatal(message: str) -> NoReturn:
    """Abort the current workflow step and run immediately without retrying."""
    raise FatalStepError(message)


class WorkflowLeaseLostError(WorkflowError):
    """Raised when a worker writes to a run that another worker has taken over."""


class _TurnEndedError(BaseException):
    """Internal control flow that ends a turn before its workflow has returned.

    A ``BaseException``, like ``asyncio.CancelledError``, so a workflow's own error handling does
    not mistake it for a failed step, wait or child.
    """


class _ScopeClosedError(_TurnEndedError):
    """An operation started in a workflow or step that is over, by a task nobody awaited."""


class _RefusedError(_TurnEndedError):
    """Internal exception for a mistake that fails the run, even if the workflow catches it.

    ``scope`` is the workflow, step attempt or branch that made it.
    """

    def __init__(self, message: str, scope: Any) -> None:
        self.scope = scope
        super().__init__(message)


class _TurnLostError(_TurnEndedError):
    """The run was cancelled, or another worker has taken it over."""


class _BackendFailedError(_TurnEndedError):
    """The store refused a call (``is_permanent``), or it or the queue is down at the moment."""

    def __init__(self, error: Exception, *, is_permanent: bool) -> None:
        self.error = error
        self.is_permanent = is_permanent
        super().__init__(str(error))


class _SuspendWorkflowError(_TurnEndedError):
    """The run waits for a timer, signal, or child."""

    def __init__(
        self,
        *,
        wake_at: datetime | None = None,
        waiting_signal: str | None = None,
        waiting_child_id: str | None = None,
    ) -> None:
        self.wake_at = wake_at
        self.waiting_signal = waiting_signal
        self.waiting_child_id = waiting_child_id
        super().__init__("Workflow suspended.")


@dataclass(frozen=True, slots=True)
class WorkflowRun:
    """Immutable snapshot of a durable workflow execution."""

    id: str
    name: str
    status: WorkflowStatus
    payload: dict[str, Any]
    result: Any = None
    error: str | None = None
    wake_at: datetime | None = None
    waiting_signal: str | None = None
    parent_run_id: str | None = None
    created_at: datetime = field(default_factory=karu_date.now)
    updated_at: datetime = field(default_factory=karu_date.now)
    completed_at: datetime | None = None
    queue: str | None = None
    lease_token: str | None = field(default=None, repr=False)
    leased_until: datetime | None = None

    def is_abandoned(self, now: datetime) -> bool:
        """Whether the run is still marked running although its worker stopped renewing it."""
        return self.status == "running" and not self.is_held(now)

    def is_held(self, now: datetime) -> bool:
        """Whether a worker is busy with the run, or was until a moment ago."""
        return self.leased_until is not None and self.leased_until > now


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Lightweight summary of a durable workflow run for listing and query APIs."""

    run_id: str
    workflow_name: str
    status: WorkflowStatus
    queue: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    error: str | None = None

    @classmethod
    def from_run(cls, run: WorkflowRun) -> RunSummary:
        return cls(
            run_id=run.id,
            workflow_name=run.name,
            status=run.status,
            queue=run.queue,
            created_at=run.created_at,
            updated_at=run.updated_at,
            completed_at=run.completed_at,
            error=run.error,
        )


@dataclass(frozen=True, slots=True)
class RunFilter:
    """Query filter for listing workflow runs via ``WorkflowManager.runs()``."""

    workflow_name: str | None = None
    status: WorkflowStatus | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class WorkflowEvent:
    """Recorded deterministic history entry with lazy JSON payload decoding."""

    seq: int
    run_id: str
    kind: str
    key: str
    payload_json: str
    created_at: datetime

    def decode_payload(self) -> Any:
        """Lazily decode ``payload_json`` on demand during replay."""
        return decode_json(self.payload_json)


class Workflow:
    """Base class for deterministic, replayable Karu workflows."""

    name: ClassVar[str] = ""
    queue: ClassVar[str | None] = None  # WORKFLOW_QUEUE, or else QUEUE_DEFAULT

    async def run(self, ctx: WorkflowContext, payload: dict[str, Any]) -> Any:
        raise NotImplementedError(f"{type(self).__qualname__} must implement async def run().")


def workflow_name_of(workflow_cls_or_name: type[Any] | str) -> str:
    """Resolve the canonical registered name for a workflow class or string."""
    if isinstance(workflow_cls_or_name, str):
        cleaned = workflow_cls_or_name.strip()
        if not cleaned:
            raise ValueError("Workflow name must be a non-empty string.")
        return cleaned
    if isinstance(workflow_cls_or_name, type):
        explicit = getattr(workflow_cls_or_name, "name", "")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        return workflow_cls_or_name.__qualname__
    raise TypeError(f"Expected a Workflow subclass or name string, got {workflow_cls_or_name!r}.")
