"""The saved history of a workflow run, as one turn reads and extends it."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Generator, Sequence
from datetime import datetime
from typing import Any, NoReturn

from karu import dates as karu_date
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
    _BackendFailedError,
    _ScopeClosedError,
    _SuspendWorkflowError,
    _TurnEndedError,
    _TurnLostError,
    clean_name,
)

__all__ = ["Journal"]

#: Waits before a failed store call is tried again on the spot. That is cheaper than repeating the
#: turn, which runs the step again whose result could not be saved.
_STORE_RETRY_DELAYS = (0.1, 0.5)


#: Operations that suspend the run, which would stop the other branches of a ``parallel`` too.
_WAITS = ("sleep", "signal", "child")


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
        retried = {ev.key for ev in events if ev.kind == "retried"}
        self._undone = {
            (kind, key)
            for ev in events
            if ev.kind == "run_failed" and ev.key in retried
            for kind, key in ev.decode_payload()["undoes"]
        }
        self._root = Scope(self)
        self._ended: _TurnEndedError | None = None
        self._stopping = asyncio.Event()  # set together with _ended
        self._active: set[Scope] = set()  # step attempts at work
        self._done = asyncio.Event()  # set, and replaced, whenever one of them is done
        self._write_lock = asyncio.Lock()
        #: The last failure raised in each task that has not started anything after it.
        self._raised: dict[asyncio.Task[Any] | None, tuple[str, str]] = {}
        for ev in events:
            self._undo_behind(ev)

    # --- Names and history ---

    def _scope(self) -> Scope:
        # The active scope is another run's when the sync queue runs a child inside a step.
        scope = active_scope.get()
        return scope if scope is not None and scope.ctx is self else self._root

    async def _enter(
        self, kind: str, auto: str, explicit: str | None
    ) -> tuple[str, str, WorkflowEvent | None]:
        """Return an operation's name and history key, and its event if one was saved before.

        A second operation under the same name is refused: it would silently replay the first.
        """
        if self._ended is not None:
            await self._stop(self._ended)
        scope = self._check_open()
        self._raised.pop(asyncio.current_task(), None)
        if scope.in_branch and kind in _WAITS:
            raise WorkflowError("A parallel branch cannot suspend; use leaf step callables.")
        if explicit is None:
            scope.counts[auto] += 1
            name = f"{auto}:{scope.counts[auto]}"
        else:
            name = clean_name(explicit, label=f"{kind} name")
        if (kind, name) in scope.used:
            raise WorkflowError(
                f"Workflow {kind} {name!r} is used twice in {self._run.name!r}: give each {kind} "
                "its own name (in a loop, include the index), and limit a step with its own "
                "timeout=, not with asyncio.timeout() around it. A step that was cut off can't "
                "be run again under its name."
            )
        scope.used.add((kind, name))
        key, attempt = stored_key(scope.key(name)), 1
        while (kind, key) in self._undone:
            attempt += 1
            # No name or path contains " >#": see replay.py.
            key = stored_key(f"{scope.key(name)} >#{attempt}")
        return name, key, self._history.get((kind, key))

    def _check_open(self) -> Scope:
        """Return the active scope, unless the workflow or step that it belongs to is over."""
        current = self._scope()
        chain = list(current.chain())
        closed = [index for index, scope in enumerate(chain) if scope.closed]
        if closed:
            for scope in chain[: closed[-1] + 1]:  # those further out go on
                scope.ended = True
            raise _ScopeClosedError(
                f"Workflow {self._run.name!r} goes on after the workflow or step that it is in "
                "has ended."
            )
        return current

    def _undo_behind(self, event: WorkflowEvent) -> None:
        """Let another try of a failed step run again what made it fail, and only that."""
        if event.kind != "step_failed":
            return
        failure = event.decode_payload()
        # Not a failure from outside the step, which would run again without a retry of the run.
        self._undone.update(
            (kind, key) for kind, key in failure["undoes"] if key.startswith(failure["path"])
        )
        if isinstance(self._ended, _SuspendWorkflowError):
            # The workflow hears of it, or tries the step again, in the next turn.
            due = self._now() if failure["final"] else karu_date.parse(failure["retry_at"])
            self._ended.wake_at = min(due, self._ended.wake_at or due)

    def _step_error(self, event: WorkflowEvent) -> WorkflowError:
        """The exception to raise for a step's final failure, noting who gets to hear of it."""
        self._raised[asyncio.current_task()] = (event.kind, event.key)
        return self._saved_error(event)

    def with_failures_beside(
        self, undoes: tuple[tuple[str, str], ...]
    ) -> tuple[tuple[str, str], ...]:
        """Add the steps that failed side by side with those in ``undoes``.

        ``asyncio.gather()`` raises the first failure only, so the workflow never heard of others.
        A flow that went on after its failure has handled it, though.
        """
        unheard = set(self._raised.values())
        finals = [
            (event, failure)
            for event in self._history.values()
            if event.kind == "step_failed" and (failure := event.decode_payload())["final"]
        ]
        beside = [
            (other.kind, other.key)
            for event, failure in finals
            if (event.kind, event.key) in undoes
            for other, others_failure in finals
            if (other.kind, other.key) in unheard
            and others_failure["scope"] == failure["scope"]
            and other.seq > failure["began"]
            and event.seq > others_failure["began"]
        ]
        return tuple(dict.fromkeys((*undoes, *beside)))

    async def _forget_rolled_back(self, scope: Scope) -> None:
        """Drop what a failed attempt saved in a database transaction that it rolled back."""
        saved = await self._store_call(lambda: self._manager.store.list_events(self._run.id))
        ids = {(event.kind, event.key) for event in saved}
        for kind, key in list(self._history):
            if key.startswith(scope.path) and (kind, key) not in ids:
                del self._history[(kind, key)]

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
        behind = tuple((kind, key) for kind, key in failure.get("undoes", ()))
        error._undoes = ((event.kind, event.key), *behind)
        return error

    def _now(self) -> datetime:
        ts: datetime = self._manager._now()
        return ts

    async def _record(self, kind: str, key: str, payload: Any) -> WorkflowEvent:

        async def _save() -> WorkflowEvent:
            event: WorkflowEvent = await self._manager.store.record_event(
                self._run.id,
                kind,
                key,
                payload,
                lease_token=self._run.lease_token,
                now=self._now(),
            )
            self._history[(kind, key)] = event
            return event

        try:
            event = await self._store_call(_save, may_refuse=True)
        except asyncio.CancelledError:
            # The work is done, so save it all the same, and know whether it was saved.
            with contextlib.suppress(Exception):
                async with self._write_lock:
                    await _save()
            raise
        self._undo_behind(event)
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
        _, key, saved = await self._enter(kind, auto, explicit)
        return (saved or await self._record(kind, key, make())).decode_payload()

    # --- Ending the turn ---

    @property
    def ended(self) -> _TurnEndedError | None:
        """Why this turn has to end, even if the workflow caught the exception saying so."""
        return self._ended

    async def _stop(self, reason: _TurnEndedError, cause: Exception | None = None) -> NoReturn:
        """End the turn, once the steps that run next to this operation are done.

        Ending it at once would cut them off halfway, and lose results they could still save.
        """
        for scope in self._scope().chain():
            scope.ended = True
            self._set_done(scope)
        ended = self._ended
        if not isinstance(ended, _SuspendWorkflowError):
            self._ended = ended or reason
        elif not isinstance(reason, _SuspendWorkflowError):
            self._ended = reason
        elif reason.wake_at is not None:  # two waits side by side: wake up for the earlier one
            ended.wake_at = min(reason.wake_at, ended.wake_at or reason.wake_at)
        self._stopping.set()
        await self._settle()
        raise reason from cause

    async def _settle(self, within: Scope | None = None) -> None:
        """Wait until no step is at work any more, except those that wait here themselves."""
        while any(
            within is None or (scope is not within and within in scope.chain())
            for scope in self._active
        ):
            await self._done.wait()

    async def close(self, scope: Scope | None = None) -> None:
        """Start nothing more in ``scope``, or in the workflow, and wait for the steps in it.

        ``asyncio.gather()`` lets the others go on when one of them fails.
        """
        scope = scope or self._root
        scope.closed = True
        await self._settle(within=scope)

    def _set_done(self, scope: Scope) -> None:
        self._active.discard(scope)
        self._done.set()
        self._done = asyncio.Event()

    @contextlib.contextmanager
    def _working(self, scope: Scope) -> Generator[None]:
        """Run a step attempt in ``scope``, up to and including saving its outcome."""
        token = active_scope.set(scope)
        self._active.add(scope)
        try:
            yield
        finally:
            self._set_done(scope)
            active_scope.reset(token)

    async def _suspend(
        self,
        *,
        wake_at: datetime | None = None,
        waiting_signal: str | None = None,
        waiting_child_id: str | None = None,
    ) -> NoReturn:
        """Suspend the run until one of these arrives."""
        await self._stop(
            _SuspendWorkflowError(
                wake_at=wake_at, waiting_signal=waiting_signal, waiting_child_id=waiting_child_id
            )
        )

    async def _store_call[T](
        self, call: Callable[[], Awaitable[T]], *, may_refuse: bool = False
    ) -> T:
        """Await a store call, which must be safe to repeat, and end the turn if it can't be done.

        The queue then repeats the turn later. But a store that ``may_refuse`` what this call
        saves, while it saves another event, would refuse it again after repeating the steps: that
        fails the run.
        """
        for delay in _STORE_RETRY_DELAYS:
            try:
                return await self._try_store(call)
            except Exception:
                await asyncio.sleep(delay)
        for is_last in (False, True):
            is_refused = False
            try:
                if may_refuse:
                    await self._try_store(self._save_probe)
                    is_refused = True
                return await self._try_store(call)
            except Exception as exc:
                if is_last or not is_refused:
                    await self._stop(_BackendFailedError(exc, is_permanent=is_refused), exc)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _try_store[T](self, call: Callable[[], Awaitable[T]]) -> T:
        try:
            # One at a time: parallel branches may share a test's single transaction.
            async with self._write_lock:
                return await call()
        except (WorkflowLeaseLostError, WorkflowNotFoundError) as exc:
            await self._stop(_TurnLostError(str(exc)), exc)

    async def _save_probe(self) -> None:
        await self._manager.store.record_event(
            self._run.id, "store_probe", "", None, lease_token=self._run.lease_token
        )

    async def _queue_call(self, call: Callable[[], Awaitable[Any]]) -> None:
        """Await a call that queues a job, and have the turn repeated later if that fails."""
        try:
            await call()
        except Exception as exc:
            await self._stop(_BackendFailedError(exc, is_permanent=False), exc)

    async def _begin_work(self) -> None:
        """Start nothing new for a run that was cancelled or that another worker took over."""
        self._check_open()
        status = await self._store_call(lambda: self._manager._renew_lease(self._run))
        if status != "running":
            await self._stop(_TurnLostError(f"This worker no longer holds run {self._run.id!r}."))
        # The turn or the step around this one may have ended in the meantime.
        if self._ended is not None:
            await self._stop(self._ended)
        self._check_open()
