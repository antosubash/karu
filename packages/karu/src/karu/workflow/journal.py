"""The saved history of a workflow run, as one turn reads and extends it."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Generator, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NoReturn

from karu._internal.errors import KaruError
from karu._internal.json import encode_json_str
from karu._internal.scope import current_tx
from karu.workflow.replay import Scope, active_scope, keyed_group, stored_key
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
    _RefusedError,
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
#: Operations whose automatic names depend on call order and would swap saved results side by side.
_KEYED_SIDE_BY_SIDE = frozenset(
    {"child", "uuid", "now", "claim_token", "resume_url", "signal_drain"}
)
#: Events that say how an operation failed.
_FAILURES = ("step_failed", "child_failed", "signal_timeout")
#: The methods whose events have another name.
_METHODS = {"signal": "wait_for_signal", "signal_drain": "inbox().drain"}


@dataclass(slots=True, eq=False)
class _Start:
    """A step that starts, or is tried again, at ``due``."""

    due: datetime
    #: Whether it suspends the run until then.
    is_suspending: bool = False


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
        # Not taken from Task.cancelling(): a TaskGroup in Python 3.12 can leave that raised.
        self._is_interrupted = False
        self._stopping = asyncio.Event()  # set together with _ended
        self._active: set[Scope] = set()  # step attempts at work
        self._starting: set[_Start] = set()  # steps that aren't at work yet
        self._changed_at = asyncio.get_running_loop().time()
        self._changed = asyncio.Event()  # set, and replaced, whenever one of these changes
        self._unheard: set[tuple[str, str]] = set()  # failures the workflow was never told of
        self._seen_failures: set[tuple[str, str]] = set()  # failures recorded or replayed here
        self._heard_by_task: dict[tuple[asyncio.Task[Any], str], int] = {}
        self._write_lock = asyncio.Lock()
        # A turn may run inside a test's transaction, but nothing in it in one of its own.
        self._outer_tx: Any = current_tx()
        self._outer_depth: int = getattr(self._outer_tx, "depth", 0)
        for ev in events:
            self._undo_behind(ev)

    # --- Names and history ---

    def _scope(self) -> Scope:
        # The active scope is another run's when the sync queue runs a child inside a step.
        scope = active_scope.get()
        return scope if scope is not None and scope.ctx is self else self._root

    def _note_handled_by_current_task(self) -> None:
        """If this task already caught a failure before the turn ended, mark it handled."""
        task = asyncio.current_task()
        scope = self._scope()
        if task is not None and (heard := self._heard_by_task.get((task, scope.path))) is not None:
            scope.last_used = max(scope.last_used, heard)

    async def _enter(
        self, kind: str, auto: str, explicit: str | None
    ) -> tuple[str, str, WorkflowEvent | None]:
        """Return an operation's name and history key, and its event if one was saved before.

        A second operation under the same name is refused: it would silently replay the first.
        """
        if self._ended is not None:
            self._note_handled_by_current_task()
            await self._stop(self._ended)
        scope = self._check_open()
        if self._opened_transaction():
            raise WorkflowError(
                f"Workflow {self._run.name!r} uses ctx.{_METHODS.get(kind, kind)}() inside a "
                "database transaction, which could roll back the workflow's history. Open the "
                "transaction inside a step, with no other ctx call in it."
            )
        scope.last_used = max(scope.last_used, scope.reached)
        if scope.in_branch and kind in _WAITS:
            raise WorkflowError("A parallel branch cannot suspend; use leaf step callables.")
        if explicit is None:
            if kind in _KEYED_SIDE_BY_SIDE and asyncio.current_task() is not scope.task:
                method = _METHODS.get(kind, kind)
                await self._refuse(
                    f"Workflow {self._run.name!r} calls ctx.{method}() without a key= in a task "
                    "that runs beside the workflow or step itself, such as one of "
                    "asyncio.gather(). When the run is replayed, the order of such calls can "
                    "change, and they would get each other's saved results. Give the call its own "
                    "key=. To keep what this run has saved, give each call its key from the "
                    f'history, such as key="{auto}:1".'
                )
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
        saved = self._history.get((kind, key))
        return name, key, saved

    async def _enter_group(self, key: str | None) -> str:
        """Return the name of a ``ctx.parallel()``, which must be the same one in every turn.

        A mistake here ends the turn: which call hears of it can depend on timing, and another one
        may have got results that aren't its own.
        """
        if self._ended is not None:
            self._note_handled_by_current_task()
            await self._stop(self._ended)
        scope = self._check_open()
        scope.last_used = max(scope.last_used, scope.reached)
        if key is not None:
            group = keyed_group(key)
        elif asyncio.current_task() is scope.task:
            scope.counts["parallel"] += 1
            group = f"parallel:{scope.counts['parallel']}"
        else:
            await self._refuse(
                f"Workflow {self._run.name!r} calls ctx.parallel() without a key= in a task that "
                "runs beside the workflow or step itself, such as one of asyncio.gather(). When "
                "the run is replayed, the order of such calls can change, and they would get each "
                "other's saved results. Give the call its own key=. To keep what this run has "
                "saved, give every ctx.parallel() in this workflow or step the number of its "
                'group in the history as the key, such as key="1" for "parallel:1".'
            )
        if ("parallel", group) in scope.used:
            await self._refuse(
                f"Workflow parallel {group!r} is used twice in {self._run.name!r}: give each "
                "ctx.parallel() its own key= (in a loop, include the index). Calls without one "
                "are numbered from 1."
            )
        scope.used.add(("parallel", group))
        return group

    async def _refuse(self, message: str) -> NoReturn:
        """Fail the run, even if the workflow catches the error, and start nothing more."""
        await self._stop(_RefusedError(message, self._scope()))

    def _opened_transaction(self) -> bool:
        tx: Any = current_tx()
        if tx is None or tx is not self._outer_tx:
            return tx is not None
        if tx.depth <= self._outer_depth:
            return False
        try:
            tx.check_owner()
        except KaruError:
            return False  # another branch is saving something
        return True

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
        if failure["final"]:
            self._wake_by(self._now())  # the workflow hears of it in the next turn

    def with_failures_beside(
        self, undoes: tuple[tuple[str, str], ...], scope: Scope | None = None
    ) -> tuple[tuple[str, str], ...]:
        """Add to ``undoes`` what else failed in ``scope`` at about the same time.

        ``asyncio.gather()`` raises the first failure only, so the workflow never heard of others.
        If it started anything after a failure, it may have handled that one, which then stays. So
        does every failure it was told of if it ended because of a mistake of its own. Only
        failures that this turn actually recorded or replayed are considered, so an already handled
        failure further down the workflow stays untouched even after code changes, while an
        unhandled failure replayed beside a refused call is undone in one retry.
        """
        is_refused = scope is None and isinstance(self._ended, _RefusedError)
        inner = self._ended.scope if is_refused else scope or self._root
        # How far each of these scopes had got when it last started something.
        reached = {each.path: each.last_used for each in (inner.chain() if is_refused else [inner])}
        beside = [
            (event.kind, event.key)
            for event in self._history.values()
            if event.kind in _FAILURES
            and (failure := event.decode_payload()).get("final", True)
            and failure["scope"] in reached
            and (
                (event.kind, event.key) in self._unheard
                or (
                    (undoes or is_refused)
                    and (event.kind, event.key) in self._seen_failures
                    and event.seq > reached[failure["scope"]]
                )
            )
        ]
        return tuple(dict.fromkeys((*undoes, *beside)))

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

    def _branches_error(self, names: Iterable[str]) -> WorkflowError | None:
        """The error of the first branch that failed. Undoing it runs all unfinished ones again."""
        scope = self._scope()
        failures: list[WorkflowEvent] = []
        undoes: list[tuple[str, str]] = []
        for name in names:
            if ("step", stored_key(scope.key(name))) in self._history:
                continue
            key, failed = self._current_failure("step_failed", name)
            undoes.append(("step_failed", key))
            if failed is not None:
                failures.append(failed)
                continue
            # Cut off, perhaps right after a failure that it could not react to any more.
            inside = scope.for_attempt(name, is_branch=True).path
            events = [event for event in self._history.values() if event.key.startswith(inside)]
            last = max(events, key=lambda event: event.seq, default=None)
            if last is not None and last.kind == "step_failed":
                undoes.append((last.kind, last.key))
        if not failures:
            return None
        error = self._saved_error(min(failures, key=lambda event: event.seq))
        error._undoes += tuple(undoes)
        return error

    def _saved_error(self, event: WorkflowEvent) -> WorkflowError:
        """The exception for a failure in the history: the same in every turn."""
        failure = event.decode_payload()
        self._seen_failures.add((event.kind, event.key))
        chain = list(self._scope().chain())
        if not any(scope.closed for scope in chain):
            self._unheard.discard((event.kind, event.key))
            for scope in chain:
                if scope.path == failure["scope"]:
                    scope.reached = max(scope.reached, event.seq)
            if (task := asyncio.current_task()) is not None:
                heard_key = (task, failure["scope"])
                self._heard_by_task[heard_key] = max(
                    self._heard_by_task.get(heard_key, 0), event.seq
                )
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
            if kind in _FAILURES:
                self._unheard.add((kind, key))
                self._seen_failures.add((kind, key))
            self._undo_behind(event)
            return event

        try:
            return await self._store_call(_save, may_refuse=True)
        except asyncio.CancelledError:
            # The work is done, so save it all the same, and know whether it was saved.
            with contextlib.suppress(Exception):
                async with self._write_lock:
                    await _save()
            raise

    def _remember(self, kind: str, key: str, payload: Any) -> None:
        """Keep an event the store recorded with a signal read, for a retry within this turn."""
        # Later than all before it, and not later than the next one: only this turn adds events.
        seq = max((event.seq for event in self._history.values()), default=0) + 1
        self._history[(kind, key)] = WorkflowEvent(
            seq=seq,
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
        if self._ended is None or (
            isinstance(self._ended, _SuspendWorkflowError)
            and not isinstance(reason, _SuspendWorkflowError)
        ):
            self._ended = reason
        elif isinstance(reason, _SuspendWorkflowError) and reason.wake_at is not None:
            self._wake_by(reason.wake_at)  # two waits side by side
        self._stopping.set()
        # In a step or branch, not forever: one next to it may wait for a lock that this one holds.
        grace = self._manager._lease_seconds if self._scope().path else None
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(grace):
                await self._settle()
        raise reason from cause

    def _wake_by(self, due: datetime) -> None:
        """If the run is about to wait, let it do so until ``due`` at the latest."""
        if isinstance(self._ended, _SuspendWorkflowError):
            self._ended.wake_at = min(due, self._ended.wake_at or due)

    async def _settle(self, within: Scope | None = None) -> None:
        """Wait until no step is at work any more, except those that wait here themselves."""
        while self._active_in(within):
            await self._changed.wait()

    def _active_in(self, within: Scope | None) -> list[Scope]:
        if within is None:
            return list(self._active)
        return [each for each in self._active if each is not within and within in each.chain()]

    async def close(self, scope: Scope | None = None, *, until: float | None = None) -> None:
        """Start nothing more in ``scope``, or in the workflow, and wait for the steps in it.

        ``asyncio.gather()`` lets the others go on when one of them fails. Those that are still at
        work ``until`` then, on the event loop's clock, are cancelled.
        """
        scope = scope or self._root
        scope.closed = True
        try:
            async with asyncio.timeout_at(until):
                await self._settle(within=scope)
        except TimeoutError:
            await self.abandon(scope)
        for start in self._starting if scope is self._root else ():
            self._wake_by(start.due)

    def idle_seconds(self) -> float:
        """For how long the workflow's code has run without a step at work or about to start."""
        if self._active or self._starting:
            return 0.0
        return asyncio.get_running_loop().time() - self._changed_at

    async def interrupt(self, body: asyncio.Task[Any]) -> None:
        """Cancel the workflow's code and its steps, and start nothing more for it."""
        self._is_interrupted = True
        self._ended = _TurnLostError(f"The turn of run {self._run.id!r} was cancelled.")
        self._stopping.set()
        await self.abandon(also=body)

    async def abandon(
        self, within: Scope | None = None, *, also: asyncio.Task[Any] | None = None
    ) -> None:
        """Cancel the steps that are still at work, before they may be repeated."""
        tasks = {scope.task for scope in self._active_in(within) if scope.task is not None}
        if also is not None:
            tasks.add(also)
        tasks.discard(asyncio.current_task())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _set_done(self, scope: Scope) -> None:
        self._active.discard(scope)
        self._note_change()

    def _note_change(self) -> None:
        self._changed_at = asyncio.get_running_loop().time()
        self._changed.set()
        self._changed = asyncio.Event()

    @contextlib.contextmanager
    def _start_at(self, due: datetime) -> Generator[_Start]:
        """Get a step ready that starts, or is tried again, at ``due``.

        A wait next to it ends the turn only after that, or wakes the run up for it.
        """
        start = _Start(due)
        self._starting.add(start)
        try:
            yield start
        finally:
            if not isinstance(self._ended, _SuspendWorkflowError):
                self._starting.discard(start)
                self._note_change()

    @contextlib.contextmanager
    def _working(self, scope: Scope) -> Generator[None]:
        """Run a step attempt or operation in ``scope``, until its outcome is saved."""
        scope.task = asyncio.current_task()
        token = active_scope.set(scope)
        self._active.add(scope)
        try:
            yield
        finally:
            self._set_done(scope)
            active_scope.reset(token)

    async def _replay_failure(self, event: WorkflowEvent) -> NoReturn:
        """Raise a saved failure, after the steps next to it have started as in the first turn.

        A wait next to it goes on only once the workflow has reacted to the failure.
        """
        self._seen_failures.add((event.kind, event.key))
        with self._start_at(self._now()):
            await asyncio.sleep(0)
        raise self._saved_error(event)

    async def _suspend(
        self,
        *,
        wake_at: datetime | None = None,
        waiting_signal: str | None = None,
        waiting_child_id: str | None = None,
    ) -> NoReturn:
        """Suspend the run until one of these arrives, once the steps next to it have started."""
        await asyncio.sleep(0)
        while self._ended is None and any(
            start.due <= self._now() and not start.is_suspending for start in self._starting
        ):
            await self._changed.wait()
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
