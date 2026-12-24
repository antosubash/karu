"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, NoReturn

from karu import dates as karu_date
from karu._internal.json import encode_json_str
from karu.workflow.durations import STEP_TIMEOUT, duration_seconds, parse_backoff, positive_duration
from karu.workflow.inbox import Inbox
from karu.workflow.job import QUEUE_TIMER_FIRST
from karu.workflow.journal import Journal, _Start
from karu.workflow.replay import (
    Scope,
    failures_behind,
    is_failure,
    is_final_failure,
    is_turn_end,
    named_branches,
    stored_key,
    without_turn_end,
)
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    _ScopeClosedError,
    _TurnEndedError,
    clean_name,
    clean_queue_name,
    clean_signal_name,
    error_text,
    fatal,
    workflow_name_of,
)

__all__ = ["WorkflowContext"]


class WorkflowContext(Journal):
    """Deterministic execution context replaying recorded steps, timers, signals, and children."""

    @property
    def run(self) -> WorkflowRun:
        return self._run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def workflow_name(self) -> str:
        return self._run.name

    # --- Steps ---

    def fatal(self, message: str) -> NoReturn:
        """Abort the current step and workflow run immediately without retrying."""
        fatal(message)

    async def step[T](
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        tries: int = 1,
        backoff: float | timedelta | Sequence[float | timedelta] | None = None,
        timeout: float | timedelta | None = None,
    ) -> T:
        """Execute ``fn`` (with optional retries/timeout) and replay its saved result afterwards.

        Raises ``StepFailedError`` once ``fn`` has failed ``tries`` times, on every replay too.
        Each step needs its own ``name``; a step that raised may be tried again under the same one.
        ``fn`` runs again if the worker dies before its result is saved, so make it safe to repeat.
        Make it async if it does I/O: a sync one blocks the worker, and ``timeout`` can't stop it.
        """
        step_name = clean_name(name, label="step name")
        if isinstance(tries, bool) or not isinstance(tries, int) or tries < 1:
            raise ValueError(f"Step tries must be an integer >= 1 (got {tries!r}).")
        result: T = await self._run_step(
            step_name,
            fn,
            tries=tries,
            backoff=parse_backoff(backoff),
            timeout=STEP_TIMEOUT if timeout is None else timeout,
        )
        return result

    async def _run_step(
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        tries: int = 1,
        backoff: tuple[float, ...] = (),
        timeout: float | timedelta = STEP_TIMEOUT,
        is_branch: bool = False,
    ) -> Any:
        scope = self._scope()
        _, key, saved = await self._enter("step", name, name)

        # Failures come first: an earlier call under this name may have failed before this one.
        before = scope.attempts[name]
        failed: WorkflowEvent | None = None  # the last failure of this call
        while True:
            failure_id = self._failure_id(scope, name, scope.attempts[name] + 1)
            past = self._history.get(failure_id)
            if failure_id in self._undone:
                before, failed = scope.attempts[name] + 1, None
            elif past is None:
                break
            else:
                failed = past
            scope.attempts[name] += 1
            if failed is not None and failed.decode_payload()["final"]:
                scope.used.discard(("step", name))
                await self._replay_failure(failed)
        if saved is not None:
            return saved.decode_payload()
        # One computed up to a fixed time may be negative by now: that try times out at once.
        seconds = timeout.total_seconds() if isinstance(timeout, timedelta) else timeout
        limit = 0.0 if seconds < 0 else duration_seconds(seconds, label="step timeout")

        async with self._manager._tracer().start_span(
            "workflow.step",
            {
                "karu.workflow.name": self._run.name,
                "karu.workflow.run_id": self._run.id,
                "karu.workflow.step": name,
            },
        ) as span:
            try:
                while True:
                    start_at = self._now()
                    if failed is not None:
                        start_at = karu_date.parse(failed.decode_payload()["retry_at"])
                    with self._start_at(start_at) as start:
                        if failed is not None:
                            await self._wait_to_retry(start)
                        await self._begin_work()
                    scope.attempts[name] += 1
                    attempt = scope.attempts[name]
                    attempt_scope = scope.for_attempt(name, is_branch=is_branch)
                    until = asyncio.get_running_loop().time() + limit
                    with self._working(attempt_scope):
                        try:
                            value = await self._attempt(attempt_scope, fn, limit)
                        except Exception as exc:
                            cause = exc
                        else:
                            cause = None
                        await self.close(attempt_scope, until=until)
                        if cause is None:
                            return (await self._record("step", key, value)).decode_payload()
                        undoes = self.with_failures_beside(failures_behind(cause), attempt_scope)
                        tried = attempt - before
                        is_final = tried >= tries or is_final_failure(cause)
                        delay = backoff[min(tried, len(backoff)) - 1] if backoff else 0.0
                        failed = await self._record(
                            *self._failure_id(scope, name, attempt),
                            {
                                "step": name,
                                "error": error_text(cause),
                                "final": is_final,
                                "fatal": is_final_failure(cause),
                                "cancelled": isinstance(cause, WorkflowCancelledError),
                                "retry_at": (self._now() + timedelta(seconds=delay)).isoformat(),
                                "undoes": undoes,
                                "scope": scope.path,  # where the step was called
                                "path": attempt_scope.path,
                            },
                        )
                    if is_final:
                        span.record_exception(cause)
                        stop = self._saved_error(failed)
                        scope.used.discard(("step", name))
                        break
            except _TurnEndedError as exc:
                stop, cause = exc, exc.__cause__
            finally:
                span.set_attribute("karu.workflow.step.attempts", scope.attempts[name] - before)
        # Raised out here so that the span doesn't show a suspended step as failed.
        raise stop from cause

    def _failure_id(self, scope: Scope, name: str, attempt: int) -> tuple[str, str]:
        return "step_failed", stored_key(scope.failure_key(name, attempt))

    async def _wait_to_retry(self, start: _Start) -> None:
        """Free the worker during a long backoff, if the queue can wake the run up again.

        Not inside another step, whose work so far would then run again.
        """
        self._check_open()
        retry_at = start.due
        clock = asyncio.get_running_loop().time
        ends_at = clock() + (retry_at - self._now()).total_seconds()
        # Real time counts too, for a test that freezes the app's clock.
        while (delay := retry_at - self._now()) > timedelta(0) and clock() < ends_at:
            if (
                delay >= QUEUE_TIMER_FIRST
                and self._scope().outer is None
                and self._manager._can_delay_jobs()
            ):
                start.is_suspending = True
                await self._suspend(wake_at=retry_at)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopping.wait(),
                    min(delay.total_seconds(), self._manager._lease_seconds / 3),
                )
            if self._ended is not None:
                await self._stop(self._ended)
            await self._begin_work()

    async def _attempt(self, scope: Scope, fn: Callable[[], Any], timeout: float) -> Any:
        task = asyncio.current_task()
        cancels = task.cancelling() if task else 0  # a TaskGroup in Python 3.12 may leave some
        try:
            try:
                value = fn()
                if inspect.isawaitable(value):
                    value = await asyncio.wait_for(value, timeout)
            except asyncio.CancelledError as exc:
                if task and task.cancelling() > cancels:
                    raise
                raise RuntimeError("something that the step awaited was cancelled") from exc
            try:
                if not scope.ended:
                    encode_json_str(value)
            except Exception as exc:
                raise FatalStepError(f"its result can't be saved as JSON: {exc}") from exc
        except (Exception, BaseExceptionGroup) as exc:
            # The step's timeout goes on while a wait in it lets the steps next to it finish.
            if scope.ended and (is_turn_end(exc) or isinstance(exc, TimeoutError)):
                raise (self._ended or _ScopeClosedError()) from None
            if self._is_interrupted:  # the step's code turned that into another error
                raise asyncio.CancelledError from exc
            if isinstance(exc, BaseExceptionGroup):
                group = without_turn_end(exc)
                if is_failure(group) and not isinstance(group, Exception):
                    raise RuntimeError(error_text(group)) from group  # one holds a cancellation
                raise group from None
            raise
        if scope.ended:
            raise self._ended or _ScopeClosedError()  # ``fn`` caught it
        return value

    async def parallel(
        self,
        *branches: Callable[[], Any] | tuple[str, Callable[[], Any]],
    ) -> list[Any]:
        """Run leaf branch callables concurrently, caching each branch for deterministic replay.

        Raises the ``StepFailedError`` of the first branch to fail and cancels the others.
        """
        if not branches:
            return []
        scope = self._scope()
        scope.counts["parallel"] += 1
        group = f"parallel:{scope.counts['parallel']}"
        resolved = named_branches(group, branches)
        scope.last_used = self._reached
        if (error := self._branches_error(resolved)) is not None:
            raise error

        tasks = [
            asyncio.create_task(self._run_step(name, branch_fn, is_branch=True))
            for name, branch_fn in resolved.items()
        ]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException as exc:
            if not is_turn_end(exc):  # otherwise each ends at its next operation
                for task in tasks:
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(exc, WorkflowError) and (error := self._branches_error(resolved)):
                raise error from exc.__cause__
            raise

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

    # --- Signals ---

    def inbox[T](self, signal_name: str, schema: type[T] | None = None) -> Inbox[T]:
        """Return a typed ``Inbox[T]`` channel bound to ``signal_name``."""
        return Inbox(self, signal_name, schema=schema)

    async def _drain_signals(
        self, signal_name: str, *, key: str | None = None
    ) -> list[tuple[Any, tuple[tuple[str, str], ...]]]:
        """Take all waiting signals, each with the event to undo if its payload is invalid."""
        _, drain_key, saved = await self._enter("signal_drain", f"signal_drain:{signal_name}", key)
        if saved is not None:
            payloads = saved.decode_payload()
        else:
            payloads = await self._store_call(
                lambda: self._manager.store.drain_signals(
                    self._run.id,
                    signal_name,
                    event_key=drain_key,
                    lease_token=self._run.lease_token,
                )
            )
            self._remember("signal_drain", drain_key, payloads)
        items = [
            (payload, ("signal_drain_item", f"{drain_key} {position}"))
            for position, payload in enumerate(payloads)
        ]
        return [(payload, (event,)) for payload, event in items if event not in self._undone]

    async def claim_token(
        self,
        signal_name: str,
        *,
        ttl: timedelta | float = timedelta(hours=24),
        key: str | None = None,
    ) -> str:
        """Generate a replay-deterministic HMAC-SHA256 signed resume token for ``signal_name``."""
        signal = clean_signal_name(signal_name)

        def _sign() -> str:
            lifetime = positive_duration(ttl, label="claim token ttl")
            keys = self._manager._claim_sign_keys()
            return sign_claim_token(self._run.id, signal, self._now() + lifetime, keys)

        token: str = await self._once("claim_token", f"claim_token:{signal}", key, _sign)
        return token

    async def resume_url(
        self,
        signal_name: str,
        value: Any = None,
        *,
        label: str = "Continue",
        ttl: timedelta | float = timedelta(hours=24),
        key: str | None = None,
    ) -> str:
        """Return a signed link that delivers ``value`` as ``signal_name``, such as "Approve".

        Needs the route from ``karu.workflow.resume_routes()``. ``label`` is the text of the button
        on its confirmation page. The value can be read, but not changed, by whoever has the link.
        """
        signal = clean_signal_name(signal_name)

        def _sign() -> str:
            lifetime = positive_duration(ttl, label="resume link ttl")
            url: str = self._manager._resume_url(
                self._run.id, signal, value, self._now() + lifetime, label=label
            )
            return url

        link: str = await self._once("resume_url", f"resume_url:{signal}", key, _sign)
        return link

    async def wait_for_signal(
        self,
        name: str,
        *,
        timeout: timedelta | float | None = None,
        key: str | None = None,
    ) -> Any:
        """Wait durably for an external signal ``name``, optionally raising on timeout."""
        payload, _ = await self._receive_signal(clean_signal_name(name), timeout=timeout, key=key)
        return payload

    async def _receive_signal(
        self, signal: str, *, timeout: timedelta | float | None, key: str | None
    ) -> tuple[Any, tuple[tuple[str, str], ...]]:
        """Wait for a signal, and return the events to undo as well if its payload is invalid."""
        name, event_key, saved = await self._enter("signal", f"signal:{signal}", key)
        with self._working(self._scope().operation()):
            return await self._take_signal(signal, name, event_key, saved, timeout)

    async def _take_signal(
        self,
        signal: str,
        name: str,
        event_key: str,
        saved: WorkflowEvent | None,
        timeout: timedelta | float | None,
    ) -> tuple[Any, tuple[tuple[str, str], ...]]:
        timeout_key, timed_out = self._current_failure("signal_timeout", name)
        events = (("signal", event_key), ("signal_timeout", timeout_key))
        if saved is not None:
            return saved.decode_payload()["payload"], events
        if timed_out is not None:
            await self._replay_failure(timed_out)

        deadline: datetime | None = None
        if timeout is not None:
            started = self._history.get(("signal_deadline", timeout_key))
            if started is None:
                seconds = duration_seconds(timeout, label="signal timeout")
                ends_at = self._now() + timedelta(seconds=seconds)
                started = await self._record(
                    "signal_deadline", timeout_key, {"deadline": ends_at.isoformat()}
                )
            deadline = karu_date.parse(started.decode_payload()["deadline"])

        found, payload = await self._store_call(
            lambda: self._manager.store.consume_signal(
                self._run.id, signal, event_key=event_key, lease_token=self._run.lease_token
            )
        )
        if found:
            self._remember("signal", event_key, {"payload": payload})
            return payload, events

        if deadline is not None and self._now() >= deadline:
            error = {
                "error": f"Workflow signal {signal!r} timed out.",
                "scope": self._scope().path,
            }
            raise self._saved_error(await self._record("signal_timeout", timeout_key, error))

        return await self._suspend(wake_at=deadline, waiting_signal=signal)

    # --- Timers, children and recorded values ---

    async def sleep(self, duration: timedelta | float, *, key: str | None = None) -> None:
        """Suspend the workflow durably until ``duration`` has elapsed on the app clock."""

        def _timer() -> dict[str, str]:
            # Only the first turn uses the duration: one computed up to a fixed time shrinks.
            seconds = duration_seconds(duration, label="sleep duration")
            return {"wake_at": (self._now() + timedelta(seconds=seconds)).isoformat()}

        timer = await self._once("sleep", "sleep", key, _timer)
        wake_at = karu_date.parse(timer["wake_at"])
        if self._now() < wake_at:
            await self._suspend(wake_at=wake_at)

    async def child(
        self,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        key: str | None = None,
        queue: str | None = None,
    ) -> Any:
        """Start a durable child workflow and suspend until it reaches a terminal state."""
        name, child_key, saved = await self._enter("child", "child", key)
        with self._working(self._scope().operation()):
            return await self._run_child(name, child_key, saved, workflow_cls, payload, queue)

    async def _run_child(
        self,
        name: str,
        child_key: str,
        saved: WorkflowEvent | None,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None,
        queue: str | None,
    ) -> Any:
        failure_key, failed = self._current_failure("child_failed", name)
        if failed is not None:
            await self._replay_failure(failed)
        child_name = workflow_name_of(workflow_cls)
        child_run: WorkflowRun | None = None
        if saved is not None:
            started = saved.decode_payload()
            if started["workflow"] != child_name:
                raise WorkflowError(
                    f"Workflow child {name!r} was {started['workflow']!r} in an earlier turn and "
                    f"is now {child_name!r}: a workflow must take the same path in every turn. "
                    "Give children that start only in some cases their own key."
                )
            child_run = await self._get_child(started["child_run_id"])
        started = 0 if saved is None else saved.seq
        is_old = child_run is not None and self._is_old_failure(child_run, failure_key, started)
        if is_old and child_run.is_held(self._now()):  # cancelled, but still finishing a step
            await self._suspend(wake_at=child_run.leased_until)
        if child_run is None:
            # Mistakes in the arguments are the workflow's own errors, not the store's.
            self._manager._resolve_workflow(workflow_cls)
            encode_json_str(dict(payload or {}))
            clean_queue_name(queue)
        was_queued = ("child_queued", failure_key) in self._history
        if child_run is None or is_old or (child_run.status == "pending" and not was_queued):
            await self._begin_work()
            if is_old:
                await self._queue_call(lambda: self._manager.retry(child_run.id))
                await self._record("child_retry", failure_key, {"child_run_id": child_run.id})
            else:  # new, or left without a job by a turn that was cut short
                if child_run is None:
                    child_run = await self._create_child(
                        child_key, child_name, workflow_cls, payload, queue
                    )
                job = {"workflow_name": child_name, "queue": child_run.queue}
                await self._queue_call(lambda: self._manager._enqueue(child_run.id, **job))
            # Otherwise each turn of a parent with many children would queue them all again.
            await self._record("child_queued", failure_key, None)
            child_run = await self._get_child(child_run.id)  # the sync queue has run it already
        if child_run.status == "completed":
            return child_run.result
        if child_run.status not in ("failed", "cancelled"):
            await self._suspend(waiting_child_id=child_run.id)
        # Saved, so that retrying the child on its own doesn't change this run's path.
        is_cancelled = child_run.status == "cancelled"
        outcome = "was cancelled" if is_cancelled else f"failed: {child_run.error}"
        ended = {
            "error": f"Child workflow {child_name!r} ({child_run.id}) {outcome}",
            "cancelled": is_cancelled,
            "child_run_id": child_run.id,
            "child_ended_at": str(child_run.completed_at),
            "scope": self._scope().path,
        }
        raise self._saved_error(await self._record("child_failed", failure_key, ended))

    def _is_old_failure(self, child: WorkflowRun, failure_key: str, started: int) -> bool:
        """Whether the child failed before this run tried again, and is yet to be retried for it."""
        if child.status not in ("failed", "cancelled") or child.completed_at is None:
            return False
        if ("child_retry", failure_key) in self._history:
            return False
        events = self._history.values()
        undone = [
            event.decode_payload()
            for event in events
            if event.kind == "child_failed" and (event.kind, event.key) in self._undone
        ]
        endings = [each["child_ended_at"] for each in undone if each["child_run_id"] == child.id]
        if str(child.completed_at) in endings:
            return True
        # Retried on its own since, or never heard of because something next to it failed first.
        return any(
            ev.kind == "retried" and ev.seq > started and child.completed_at <= ev.created_at
            for ev in events
        )

    async def _get_child(self, child_run_id: str) -> WorkflowRun:
        child: WorkflowRun | None = await self._store_call(
            lambda: self._manager.store.get_run(child_run_id)
        )
        if child is None:
            raise WorkflowNotFoundError(f"Child workflow run {child_run_id!r} not found.")
        return child

    async def _create_child(
        self,
        child_key: str,
        child_name: str,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None,
        queue: str | None,
    ) -> WorkflowRun:
        # A fixed id, so a turn repeated after a crash finds the child it already started.
        child_run_id = uuid.uuid5(uuid.NAMESPACE_OID, f"{self._run.id}:{child_key}").hex
        await self._store_call(
            lambda: self._manager._create_child(
                workflow_cls, payload, run_id=child_run_id, parent_run_id=self._run.id, queue=queue
            ),
            may_refuse=True,
        )
        started = {"child_run_id": child_run_id, "workflow": child_name}
        await self._record("child", child_key, started)
        return await self._get_child(child_run_id)

    async def now(self, *, key: str | None = None) -> datetime:
        """Return a deterministic timestamp recorded in history on first invocation."""
        return karu_date.parse(await self._once("now", "now", key, lambda: self._now().isoformat()))

    async def uuid(self, *, key: str | None = None) -> str:
        """Return a deterministic UUID4 string recorded in history on first invocation."""
        generated: str = await self._once("uuid", "uuid", key, lambda: str(uuid.uuid4()))
        return generated
