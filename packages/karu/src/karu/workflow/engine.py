"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, NoReturn

from karu import dates as karu_date
from karu._internal.json import encode_json_str
from karu.workflow.durations import duration_seconds, parse_backoff, positive_duration
from karu.workflow.inbox import Inbox
from karu.workflow.job import QUEUE_TIMER_FIRST
from karu.workflow.journal import Journal
from karu.workflow.replay import FailureOrigin, Scope, active_scope, stored_key
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
    StepFailedError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    _TurnEndedError,
    clean_name,
    clean_signal_name,
    error_text,
    fatal,
    workflow_name_of,
)

__all__ = ["WorkflowContext"]


def _is_final(exc: BaseException) -> bool:
    """Whether trying again is pointless: ``fatal()``, here or in an inner step, or a cancel."""
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_final(inner) for inner in exc.exceptions)
    return isinstance(exc, (FatalStepError, WorkflowCancelledError)) or (
        isinstance(exc, StepFailedError) and exc.fatal
    )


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
        _, key, saved = self._enter("step", name, name)

        # Failures come first: an earlier call under this name may have failed before this one.
        before = scope.attempts[name]
        failed: WorkflowEvent | None = None  # the last failure of this call
        while past := self._history.get(self._failure_id(scope, name, scope.attempts[name] + 1)):
            scope.attempts[name] += 1
            if (past.kind, past.key) in self._undone:
                before, failed = scope.attempts[name], None
                continue
            failed = past
            if past.decode_payload()["final"]:
                scope.used.discard(("step", name))
                raise self._saved_error(past)
        if saved is not None:
            return saved.decode_payload()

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
                    scope.attempts[name] += 1
                    attempt = scope.attempts[name]
                    try:
                        value = await self._attempt(
                            scope.for_attempt(name, attempt, is_branch=is_branch), fn, timeout
                        )
                    except Exception as exc:
                        tried = attempt - before
                        is_final = tried >= tries or _is_final(exc)
                        delay = backoff[min(tried, len(backoff)) - 1] if backoff else 0.0
                        failed = await self._record(
                            *self._failure_id(scope, name, attempt),
                            {
                                "step": name,
                                "error": error_text(exc),
                                "final": is_final,
                                "fatal": _is_final(exc),
                                "cancelled": isinstance(exc, WorkflowCancelledError),
                                "retry_at": (self._now() + timedelta(seconds=delay)).isoformat(),
                                "child_run_ids": FailureOrigin.of(exc).child_run_ids,
                            },
                        )
                        if is_final:
                            span.record_exception(exc)
                            stop, cause = self._saved_error(failed), exc
                            scope.used.discard(("step", name))
                            break
                    else:
                        return (await self._record("step", key, value)).decode_payload()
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
        delay = retry_at - self._now()
        if delay <= timedelta(0):
            return
        if (
            delay >= QUEUE_TIMER_FIRST
            and self._scope().outer is None
            and self._manager._can_delay_jobs()
        ):
            raise self._suspension(wake_at=retry_at)
        await asyncio.sleep(delay.total_seconds())

    async def _attempt(self, scope: Scope, fn: Callable[[], Any], timeout: float | None) -> Any:
        await self._begin_work()
        token = active_scope.set(scope)
        try:
            value = fn()
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout)
            try:
                encode_json_str(value)
            except Exception as exc:
                raise FatalStepError(f"its result can't be saved as JSON: {exc}") from exc
        except Exception:
            if scope.ended and self._ended is not None:
                raise self._ended from None
            raise
        finally:
            active_scope.reset(token)
        if scope.ended and self._ended is not None:
            raise self._ended  # ``fn`` caught it, for example in a TaskGroup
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

        failed = [
            event
            for name in resolved
            if (event := self._current_failure("step_failed", name)[1]) is not None
        ]
        if failed:
            raise self._saved_error(min(failed, key=lambda event: event.seq))

        tasks = [
            asyncio.create_task(self._run_step(name, branch_fn, is_branch=True))
            for name, branch_fn in resolved.items()
        ]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    # --- Signals ---

    def inbox[T](self, signal_name: str, schema: type[T] | None = None) -> Inbox[T]:
        """Return a typed ``Inbox[T]`` channel bound to ``signal_name``."""
        return Inbox(self, signal_name, schema=schema)

    async def _drain_signals(self, signal_name: str, *, key: str | None = None) -> list[Any]:
        _, drain_key, saved = self._enter("signal_drain", f"signal_drain:{signal_name}", key)
        if saved is not None:
            return list(saved.decode_payload())
        items: list[Any] = await self._store_call(
            lambda: self._manager.store.drain_signals(
                self._run.id,
                signal_name,
                event_key=drain_key,
                lease_token=self._run.lease_token,
            )
        )
        self._remember("signal_drain", drain_key, items)
        return items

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
        signal = clean_signal_name(name)
        name, event_key, saved = self._enter("signal", f"signal:{signal}", key)
        if saved is not None:
            return saved.decode_payload()["payload"]
        timeout_key, timed_out = self._current_failure("signal_timeout", name)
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
            return payload

        if deadline is not None and self._now() >= deadline:
            error = {"error": f"Workflow signal {signal!r} timed out."}
            raise self._saved_error(await self._record("signal_timeout", timeout_key, error))

        raise self._suspension(wake_at=deadline, waiting_signal=signal)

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
            raise self._suspension(wake_at=wake_at)

    async def child(
        self,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        key: str | None = None,
        queue: str | None = None,
    ) -> Any:
        """Start a durable child workflow and suspend until it reaches a terminal state."""
        name, child_key, saved = self._enter("child", "child", key)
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
            child_run_id = await self._start_child(child_key, workflow_cls, payload, queue)
        child_run: WorkflowRun | None = await self._store_call(
            lambda: self._manager.store.get_run(child_run_id)
        )
        if child_run is None:
            raise WorkflowNotFoundError(f"Child workflow run {child_run_id!r} not found.")
        if child_run.status == "completed":
            return child_run.result
        if child_run.status not in ("failed", "cancelled"):
            raise self._suspension(waiting_child_id=child_run_id)
        # Saved, so that retrying the child on its own doesn't change this run's path.
        is_cancelled = child_run.status == "cancelled"
        outcome = "was cancelled" if is_cancelled else f"failed: {child_run.error}"
        ended = {
            "error": f"Child workflow {child_name!r} ({child_run_id}) {outcome}",
            "cancelled": is_cancelled,
            "child_run_ids": [child_run_id],
        }
        raise self._saved_error(await self._record("child_failed", failure_key, ended))

    async def _start_child(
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
            lambda: self._manager._start_child(
                workflow_cls, data, run_id=child_run_id, parent_run_id=self._run.id, queue=queue
            )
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
