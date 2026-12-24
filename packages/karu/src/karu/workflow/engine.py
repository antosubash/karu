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
from karu.workflow.durations import duration_seconds, parse_backoff, positive_duration
from karu.workflow.inbox import Inbox
from karu.workflow.job import QUEUE_TIMER_FIRST
from karu.workflow.journal import Journal
from karu.workflow.replay import Scope, failures_behind, is_turn_end, stored_key
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
    StepFailedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    _ScopeClosedError,
    _TurnEndedError,
    clean_name,
    clean_signal_name,
    error_text,
    fatal,
    workflow_name_of,
)

__all__ = ["WorkflowContext", "is_own_cancellation"]


def _is_final(exc: BaseException) -> bool:
    """Whether trying again is pointless: ``fatal()``, here or in an inner step, or a cancel."""
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_final(inner) for inner in exc.exceptions)
    return isinstance(exc, (FatalStepError, WorkflowCancelledError)) or (
        isinstance(exc, StepFailedError) and exc.fatal
    )


def _failures_in(group: BaseExceptionGroup[Any]) -> BaseExceptionGroup[Any]:
    """``group`` without the end of the turn, which a wait in another task of it may have added."""
    return group.split(_TurnEndedError)[1] or group


def is_own_cancellation(exc: BaseException) -> bool:
    """Whether ``exc`` cancels the current task, not just something that the task awaited."""
    task = asyncio.current_task()
    return isinstance(exc, asyncio.CancelledError) and (task is None or task.cancelling() > 0)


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
        """
        step_name = clean_name(name, label="step name")
        if isinstance(tries, bool) or not isinstance(tries, int) or tries < 1:
            raise ValueError(f"Step tries must be an integer >= 1 (got {tries!r}).")
        result: T = await self._run_step(
            step_name,
            fn,
            tries=tries,
            backoff=parse_backoff(backoff),
            timeout=(None if timeout is None else duration_seconds(timeout, label="step timeout")),
        )
        return result

    async def _run_step(
        self,
        name: str,
        fn: Callable[[], Any],
        *,
        tries: int = 1,
        backoff: tuple[float, ...] = (),
        timeout: float | None = None,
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
                raise self._saved_error(failed)
        if saved is not None:
            return saved.decode_payload()
        if failed is not None:
            began = failed.decode_payload()["began"]
        else:
            began = max((event.seq for event in self._history.values()), default=0)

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
                    if failed is not None:
                        retry_at = failed.decode_payload()["retry_at"]
                        await self._wait_to_retry(karu_date.parse(retry_at))
                    await self._begin_work()
                    scope.attempts[name] += 1
                    attempt = scope.attempts[name]
                    attempt_scope = scope.for_attempt(name, is_branch=is_branch)
                    with self._working(attempt_scope):
                        try:
                            value = await self._attempt(attempt_scope, fn, timeout)
                        except Exception as exc:
                            cause = exc
                        else:
                            cause = None
                        await self.close(attempt_scope)
                        if cause is None:
                            return (await self._record("step", key, value)).decode_payload()
                        undoes = self.with_failures_beside(failures_behind(cause))
                        await self._forget_rolled_back(attempt_scope)
                        tried = attempt - before
                        is_final = tried >= tries or _is_final(cause)
                        delay = backoff[min(tried, len(backoff)) - 1] if backoff else 0.0
                        failed = await self._record(
                            *self._failure_id(scope, name, attempt),
                            {
                                "step": name,
                                "error": error_text(cause),
                                "final": is_final,
                                "fatal": _is_final(cause),
                                "cancelled": isinstance(cause, WorkflowCancelledError),
                                "retry_at": (self._now() + timedelta(seconds=delay)).isoformat(),
                                "undoes": undoes,
                                "scope": scope.path,  # where the step was called
                                "path": attempt_scope.path,
                                "began": began,  # the last event before the first try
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

    async def _wait_to_retry(self, retry_at: datetime) -> None:
        """Free the worker during a long backoff, if the queue can wake the run up again.

        Not inside another step, whose work so far would then run again.
        """
        clock = asyncio.get_running_loop().time
        ends_at = clock() + (retry_at - self._now()).total_seconds()
        # Real time counts too, for a test that freezes the app's clock.
        while (delay := retry_at - self._now()) > timedelta(0) and clock() < ends_at:
            if (
                delay >= QUEUE_TIMER_FIRST
                and self._scope().outer is None
                and self._manager._can_delay_jobs()
            ):
                await self._suspend(wake_at=retry_at)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stopping.wait(),
                    min(delay.total_seconds(), self._manager._lease_seconds / 3),
                )
            if self._ended is not None:
                await self._stop(self._ended)
            await self._begin_work()

    async def _attempt(self, scope: Scope, fn: Callable[[], Any], timeout: float | None) -> Any:
        try:
            try:
                value = fn()
                if inspect.isawaitable(value):
                    value = await asyncio.wait_for(value, timeout)
            except asyncio.CancelledError as exc:
                if is_own_cancellation(exc):
                    raise
                raise RuntimeError("something that the step awaited was cancelled") from exc
            try:
                encode_json_str(value)
            except Exception as exc:
                raise FatalStepError(f"its result can't be saved as JSON: {exc}") from exc
        except (Exception, BaseExceptionGroup) as exc:
            if scope.ended and is_turn_end(exc):
                raise (self._ended or _ScopeClosedError()) from None
            if isinstance(exc, BaseExceptionGroup):
                raise _failures_in(exc) from None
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
        resolved: dict[str, Callable[[], Any]] = {}
        for idx, branch in enumerate(branches):
            if (
                isinstance(branch, tuple)
                and len(branch) == 2
                and isinstance(branch[0], str)
                and callable(branch[1])
            ):
                name = f"{group}:name:{clean_name(branch[0], label='parallel branch name')}"
                branch_fn = branch[1]
            elif callable(branch):
                name, branch_fn = f"{group}:branch_{idx}", branch
            else:
                raise TypeError(
                    "ctx.parallel() expects zero-arg callables or (name, callable) tuples."
                )
            if name in resolved:
                raise ValueError(f"Duplicate parallel branch name {name!r}.")
            resolved[name] = branch_fn

        if (error := self._branches_error(resolved)) is not None:
            raise error

        tasks = [
            asyncio.create_task(self._run_step(name, branch_fn, is_branch=True))
            for name, branch_fn in resolved.items()
        ]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException as exc:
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
        lifetime = positive_duration(ttl, label="claim token ttl")

        def _sign() -> str:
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
        lifetime = positive_duration(ttl, label="resume link ttl")

        def _sign() -> str:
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
        timeout_key, timed_out = self._current_failure("signal_timeout", name)
        events = (("signal", event_key), ("signal_timeout", timeout_key))
        if saved is not None:
            return saved.decode_payload()["payload"], events
        if timed_out is not None:
            raise self._saved_error(timed_out)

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
            error = {"error": f"Workflow signal {signal!r} timed out."}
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
        failure_key, failed = self._current_failure("child_failed", name)
        if failed is not None:
            raise self._saved_error(failed)
        child_name = workflow_name_of(workflow_cls)
        if saved is not None:
            started = saved.decode_payload()
            if started["workflow"] != child_name:
                raise WorkflowError(
                    f"Workflow child {name!r} was {started['workflow']!r} in an earlier turn and "
                    f"is now {child_name!r}: a workflow must take the same path in every turn. "
                    "Give children that start only in some cases their own key."
                )
            child_run_id = str(started["child_run_id"])
        else:
            child_run_id = await self._create_child(child_key, workflow_cls, payload, queue)
        child_run: WorkflowRun | None = await self._store_call(
            lambda: self._manager.store.get_run(child_run_id)
        )
        if child_run is None:
            raise WorkflowNotFoundError(f"Child workflow run {child_run_id!r} not found.")
        if child_run.status == "completed":
            return child_run.result
        if child_run.status in ("failed", "cancelled"):
            if self._is_old_failure(child_run, failure_key):
                await self._begin_work()
                if child_run.is_held(self._now()):  # cancelled, but still finishing a step
                    await self._suspend(wake_at=child_run.leased_until)
                await self._queue_call(lambda: self._manager.retry(child_run_id))
                await self._record("child_retry", failure_key, {"child_run_id": child_run_id})
                await self._suspend(waiting_child_id=child_run_id)
        else:
            if child_run.status == "pending":  # new, or left without a job by a turn cut short
                await self._begin_work()
                await self._queue_call(
                    lambda: self._manager._enqueue(
                        child_run_id, workflow_name=child_run.name, queue=child_run.queue
                    )
                )
            await self._suspend(waiting_child_id=child_run_id)
        # Saved, so that retrying the child on its own doesn't change this run's path.
        is_cancelled = child_run.status == "cancelled"
        outcome = "was cancelled" if is_cancelled else f"failed: {child_run.error}"
        ended = {
            "error": f"Child workflow {child_name!r} ({child_run_id}) {outcome}",
            "cancelled": is_cancelled,
            "child_run_id": child_run_id,
        }
        raise self._saved_error(await self._record("child_failed", failure_key, ended))

    def _is_old_failure(self, child: WorkflowRun, failure_key: str) -> bool:
        """Whether the child ended before this run tried again, and has yet to be retried for it."""
        if ("child_retry", failure_key) in self._history:
            return False
        events = self._history.values()
        is_undone = any(
            event.kind == "child_failed"
            and (event.kind, event.key) in self._undone
            and event.decode_payload()["child_run_id"] == child.id
            for event in events
        )
        tried_again = [ev.created_at for ev in events if ev.kind in ("retried", "step_failed")]
        return (
            is_undone and child.completed_at is not None and child.completed_at <= max(tried_again)
        )

    async def _create_child(
        self,
        child_key: str,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None,
        queue: str | None,
    ) -> str:
        # Mistakes in the arguments are the workflow's own errors, not the store's.
        self._manager._resolve_workflow(workflow_cls)
        data = dict(payload) if payload is not None else {}
        encode_json_str(data)
        await self._begin_work()
        # A fixed id, so a turn repeated after a crash finds the child it already started.
        child_run_id = uuid.uuid5(uuid.NAMESPACE_OID, f"{self._run.id}:{child_key}").hex
        await self._store_call(
            lambda: self._manager._create_child(
                workflow_cls, data, run_id=child_run_id, parent_run_id=self._run.id, queue=queue
            ),
            may_refuse=True,
        )
        started = {"child_run_id": child_run_id, "workflow": workflow_name_of(workflow_cls)}
        await self._record("child", child_key, started)
        return child_run_id

    async def now(self, *, key: str | None = None) -> datetime:
        """Return a deterministic timestamp recorded in history on first invocation."""
        return karu_date.parse(await self._once("now", "now", key, lambda: self._now().isoformat()))

    async def uuid(self, *, key: str | None = None) -> str:
        """Return a deterministic UUID4 string recorded in history on first invocation."""
        generated: str = await self._once("uuid", "uuid", key, lambda: str(uuid.uuid4()))
        return generated
