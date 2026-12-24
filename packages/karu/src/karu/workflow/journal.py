"""The saved history of a workflow run, as one turn reads and extends it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

from karu._internal.json import encode_json_str
from karu.workflow.replay import Scope, active_scope, stored_key
from karu.workflow.types import (
    StepFailedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowTimeoutError,
    _StoreFailedError,
    _SuspendWorkflowError,
    _TurnEndedError,
    _TurnLostError,
    clean_name,
)

__all__ = ["Journal"]

#: Waits before a failed store call is tried again on the spot. That is cheaper than repeating the
#: turn, which runs the step again whose result could not be saved.
_STORE_RETRY_DELAYS = (0.1, 0.5)


class Journal:
    """What one turn knows of its run's history and adds to it, and why the turn has to end."""

    def __init__(
        self,
        run: WorkflowRun,
        manager: Any,
        events: Sequence[WorkflowEvent],
    ) -> None:
        self._run = run
        self._manager = manager
        self._history: dict[tuple[str, str], WorkflowEvent] = {
            (ev.kind, ev.key): ev for ev in events
        }
        # A run only gets another turn after it failed when it is retried.
        self._undone = {
            (kind, key)
            for ev in events
            if ev.kind == "run_failed"
            for kind, key in ev.decode_payload()["events"]
        }
        self._root = Scope(self)
        self._ended: _TurnEndedError | None = None
        self._write_lock = asyncio.Lock()

    # --- Names and history ---

    def _scope(self) -> Scope:
        # The active scope is another run's when the sync queue runs a child inside a step.
        scope = active_scope.get()
        return scope if scope is not None and scope.ctx is self else self._root

    def _enter(
        self, kind: str, auto: str, explicit: str | None
    ) -> tuple[str, str, WorkflowEvent | None]:
        """Return an operation's name and history key, and its event if one was saved before.

        A second operation under the same name is refused: it would silently replay the first.
        """
        if self._ended is not None:
            raise self._ended
        scope = self._scope()
        if explicit is None:
            scope.counts[auto] += 1
            name = f"{auto}:{scope.counts[auto]}"
        else:
            name = clean_name(explicit, label=f"{kind} name")
        if (kind, name) in scope.used:
            raise WorkflowError(
                f"Workflow {kind} {name!r} is used twice in {self._run.name!r}: give each {kind} "
                "its own name (in a loop, include the index)."
            )
        scope.used.add((kind, name))
        key = stored_key(scope.key(name))
        return name, key, self._history.get((kind, key))

    def _current_failure(self, kind: str, name: str) -> tuple[str, WorkflowEvent | None]:
        """Return the key for a failure of this operation, and its event if it is saved.

        Each ``retry()`` of a run that ended because of it moves on to a new key.
        """
        scope = self._scope()
        attempt = 1
        while True:
            key = stored_key(scope.failure_key(name, attempt))
            if (kind, key) not in self._undone:
                return key, self._history.get((kind, key))
            attempt += 1

    def _saved_error(self, event: WorkflowEvent) -> WorkflowError:
        """The exception for a failure in the history: the same in every turn."""
        failure = event.decode_payload()
        error: WorkflowError
        if failure.get("cancelled"):
            error = WorkflowCancelledError(failure["error"])
        elif event.kind == "step_failed":
            error = StepFailedError(failure["step"], failure["error"], fatal=failure["fatal"])
        elif event.kind == "signal_timeout":
            error = WorkflowTimeoutError(failure["error"])
        else:
            error = WorkflowError(failure["error"])
        error._saved_as = (event.kind, event.key)
        error._child_run_ids = tuple(failure.get("child_run_ids", ()))
        return error

    def _now(self) -> datetime:
        ts: datetime = self._manager._now()
        return ts

    async def _record(self, kind: str, key: str, payload: Any) -> WorkflowEvent:
        event: WorkflowEvent = await self._store_call(
            lambda: self._manager.store.record_event(
                self._run.id,
                kind,
                key,
                payload,
                lease_token=self._run.lease_token,
                now=self._now(),
            )
        )
        self._history[(kind, key)] = event
        return event

    def _remember(self, kind: str, key: str, payload: Any) -> None:
        """Keep an event the store recorded with a signal read, for a retry within this turn."""
        self._history[(kind, key)] = WorkflowEvent(
            seq=0,
            run_id=self._run.id,
            kind=kind,
            key=key,
            payload_json=encode_json_str(payload),
            created_at=self._now(),
        )

    async def _once(
        self, kind: str, auto: str, explicit: str | None, make: Callable[[], Any]
    ) -> Any:
        """Return the value that ``make`` gave the first time the workflow got here."""
        _, key, saved = self._enter(kind, auto, explicit)
        return (saved or await self._record(kind, key, make())).decode_payload()

    # --- Ending the turn ---

    @property
    def ended(self) -> _TurnEndedError | None:
        """Why this turn has to end, even if the workflow caught the exception saying so."""
        return self._ended

    def _end(self, reason: _TurnEndedError) -> _TurnEndedError:
        """Note why the turn ends, and return the exception to raise."""
        scope: Scope | None = self._scope()
        while scope is not None:
            scope.ended = True
            scope = scope.outer
        if self._ended is None:
            self._ended = reason
        return reason

    def _suspension(
        self,
        *,
        wake_at: datetime | None = None,
        waiting_signal: str | None = None,
        waiting_child_id: str | None = None,
    ) -> BaseException:
        """Return the exception that suspends the run until one of these arrives."""
        if self._scope().in_branch:
            return WorkflowError("A parallel branch cannot suspend; use leaf step callables.")
        return self._end(
            _SuspendWorkflowError(
                wake_at=wake_at, waiting_signal=waiting_signal, waiting_child_id=waiting_child_id
            )
        )

    async def _store_call[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """Await a store call, which must be safe to repeat, and end the turn if it can't be done.

        A store that is down makes the queue repeat the turn later. One that still answers refuses
        this call for good, and repeating the turn would only repeat its steps.
        """
        for delay in (*_STORE_RETRY_DELAYS, None):
            try:
                # One at a time: parallel branches may share a test's single transaction.
                async with self._write_lock:
                    return await call()
            except (WorkflowLeaseLostError, WorkflowNotFoundError) as exc:
                raise self._end(_TurnLostError(str(exc))) from exc
            except Exception as exc:
                if delay is None:
                    is_permanent = await self._store_answers()
                    raise self._end(_StoreFailedError(exc, is_permanent=is_permanent)) from exc
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _store_answers(self) -> bool:
        try:
            async with self._write_lock:
                await self._manager.store.get_run(self._run.id)
        except Exception:
            return False
        return True

    async def _begin_work(self) -> None:
        """Start nothing new for a run that was cancelled or that another worker took over."""
        if not await self._store_call(lambda: self._manager._renew_lease(self._run)):
            raise self._end(_TurnLostError(f"This worker no longer holds run {self._run.id!r}."))
