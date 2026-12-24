"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, NoReturn

from karu import dates as karu_date
from karu._internal.json import encode_json_str
from karu.workflow.durations import duration_seconds, parse_backoff, positive_duration
from karu.workflow.inbox import Inbox
from karu.workflow.job import QUEUE_TIMER_FIRST
from karu.workflow.replay import Scope, active_scope, root_scope, stored_key
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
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
    clean_signal_name,
    error_text,
    fatal,
)

__all__ = ["WorkflowContext"]


def _is_final(exc: Exception) -> bool:
    """Whether trying again is pointless: ``fatal()``, here or in an inner step, or a cancel."""
    return isinstance(exc, (FatalStepError, WorkflowCancelledError)) or (
        isinstance(exc, StepFailedError) and exc.fatal
    )


def _saved_error(step: str, failure: Mapping[str, Any]) -> WorkflowError:
    """The exception for a failure in the history: the same in every turn."""
    if failure["cancelled"]:
        return WorkflowCancelledError(failure["error"])
    return StepFailedError(step, failure["error"], fatal=failure["fatal"])


class WorkflowContext:
    """Deterministic execution context replaying recorded steps, timers, signals, and children."""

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
        self._root = root_scope(self, retries=sum(ev.kind == "retry" for ev in events))
        self._ended: _TurnEndedError | None = None
        self._write_lock = asyncio.Lock()

    @property
    def run(self) -> WorkflowRun:
        return self._run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def workflow_name(self) -> str:
        return self._run.name

    # --- Names and history ---

    def _scope(self) -> Scope:
        # The active scope is another run's when the sync queue runs a child inside a step.
        scope = active_scope.get()
        return scope if scope is not None and scope.ctx is self else self._root

    def _enter(
        self, kind: str, auto: str, explicit: str | None
    ) -> tuple[str, WorkflowEvent | None]:
        """Name an operation; return its history key, and its event if an earlier turn saved one.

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
        return key, self._history.get((kind, key))

    def _now(self) -> datetime:
        ts: datetime = self._manager._now()
        return ts

    async def _record(self, kind: str, key: str, payload: Any) -> Any:
        """Save an event and return its payload as later turns will read it."""
        async with self._storing():
            event: WorkflowEvent = await self._manager.store.record_event(
                self._run.id,
                kind,
                key,
                payload,
                lease_token=self._run.lease_token,
                now=self._now(),
            )
        self._history[(kind, key)] = event
        return event.decode_payload()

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
        key, saved = self._enter(kind, auto, explicit)
        return saved.decode_payload() if saved else await self._record(kind, key, make())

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

    @contextlib.asynccontextmanager
    async def _storing(self) -> AsyncGenerator[None]:
        """Guard a store call: if it fails, the turn ends and the queue repeats it later."""
        try:
            # One at a time: parallel branches may share a test's single transaction.
            async with self._write_lock:
                yield
        except (WorkflowLeaseLostError, WorkflowNotFoundError) as exc:
            raise self._end(_TurnLostError(str(exc))) from exc
        except Exception as exc:
            raise self._end(_StoreFailedError(exc)) from exc

    async def _begin_work(self) -> None:
        """Start nothing new for a run that was cancelled or that another worker took over."""
        async with self._storing():
            held = await self._manager._renew_lease(self._run)
        if not held:
            raise self._end(_TurnLostError(f"This worker no longer holds run {self._run.id!r}."))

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
        key, saved = self._enter("step", name, name)
        if saved is not None:
            return saved.decode_payload()

        before = scope.attempts[name]  # those of an earlier call that raised
        failure: dict[str, Any] = {}  # the last one
        while past := self._history.get(self._failure_id(scope, name, scope.attempts[name] + 1)):
            scope.attempts[name] += 1
            failure = past.decode_payload()
            if failure["final"]:
                scope.used.discard(("step", name))
                raise _saved_error(name, failure)

        cause: Exception | None = None
        ended: _TurnEndedError | None = None
        async with self._manager._tracer().start_span(
            "workflow.step",
            {
                "karu.workflow.name": self._run.name,
                "karu.workflow.run_id": self._run.id,
                "karu.workflow.step": name,
            },
        ) as span:
            try:
                while not failure.get("final"):
                    if failure:
                        await self._wait_to_retry(karu_date.parse(failure["retry_at"]))
                    scope.attempts[name] += 1
                    attempt = scope.attempts[name]
                    try:
                        value = await self._attempt(
                            scope.for_attempt(name, attempt, is_branch=is_branch), fn, timeout
                        )
                    except Exception as exc:
                        cause = exc
                        tried = attempt - before
                        delay = backoff[min(tried, len(backoff)) - 1] if backoff else 0.0
                        failure = await self._record(
                            *self._failure_id(scope, name, attempt),
                            {
                                "error": error_text(exc),
                                "final": tried >= tries or _is_final(exc),
                                "fatal": _is_final(exc),
                                "cancelled": isinstance(exc, WorkflowCancelledError),
                                "retry_at": (self._now() + timedelta(seconds=delay)).isoformat(),
                            },
                        )
                    else:
                        return await self._record("step", key, value)
                if cause is not None:
                    span.record_exception(cause)
            except _TurnEndedError as exc:
                ended = exc
            finally:
                span.set_attribute("karu.workflow.step.attempts", scope.attempts[name] - before)
        # Raised out here so that the span doesn't show a suspended step as failed.
        if ended is not None:
            raise ended
        scope.used.discard(("step", name))
        raise _saved_error(name, failure) from cause

    def _failure_id(self, scope: Scope, name: str, attempt: int) -> tuple[str, str]:
        return "step_failed", stored_key(scope.failure_key(name, attempt))

    async def _wait_to_retry(self, retry_at: datetime) -> None:
        """Free the worker during a long backoff where the queue can wake the run up again."""
        delay = retry_at - self._now()
        if delay <= timedelta(0):
            return
        if (
            delay >= QUEUE_TIMER_FIRST
            and not self._scope().in_branch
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
            (event.seq, name, event)
            for name in resolved
            if (event := self._history.get(self._failure_id(scope, name, 1))) is not None
        ]
        if failed:
            _, name, event = min(failed)
            raise _saved_error(name, event.decode_payload())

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
        drain_key, saved = self._enter("signal_drain", f"signal_drain:{signal_name}", key)
        if saved is not None:
            return list(saved.decode_payload())
        async with self._storing():
            items: list[Any] = await self._manager.store.drain_signals(
                self._run.id,
                signal_name,
                event_key=drain_key,
                lease_token=self._run.lease_token,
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
        event_key, saved = self._enter("signal", f"signal:{signal}", key)
        if saved is not None:
            data = saved.decode_payload()
            if data["timed_out"]:
                raise WorkflowTimeoutError(f"Workflow signal {signal!r} timed out.")
            return data["payload"]

        deadline: datetime | None = None
        if timeout is not None:
            seconds = duration_seconds(timeout, label="signal timeout")
            started = self._history.get(("signal_deadline", event_key))
            limit = (
                started.decode_payload()
                if started is not None
                else await self._record(
                    "signal_deadline",
                    event_key,
                    {"deadline": (self._now() + timedelta(seconds=seconds)).isoformat()},
                )
            )
            deadline = karu_date.parse(limit["deadline"])

        async with self._storing():
            found, payload = await self._manager.store.consume_signal(
                self._run.id, signal, event_key=event_key, lease_token=self._run.lease_token
            )
        if found:
            self._remember("signal", event_key, {"timed_out": False, "payload": payload})
            return payload

        if deadline is not None and self._now() >= deadline:
            await self._record("signal", event_key, {"timed_out": True, "payload": None})
            raise WorkflowTimeoutError(f"Workflow signal {signal!r} timed out.")

        raise self._suspension(wake_at=deadline, waiting_signal=signal)

    # --- Timers, children and recorded values ---

    async def sleep(self, duration: timedelta | float, *, key: str | None = None) -> None:
        """Suspend the workflow durably until ``duration`` has elapsed on the app clock."""
        seconds = duration_seconds(duration, label="sleep duration")
        timer = await self._once(
            "sleep",
            "sleep",
            key,
            lambda: {"wake_at": (self._now() + timedelta(seconds=seconds)).isoformat()},
        )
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
        child_key, saved = self._enter("child", "child", key)
        failure_key = stored_key(self._scope().failure_path + child_key)
        failed = self._history.get(("child_failed", failure_key))
        failure = None if failed is None else failed.decode_payload()
        if failure is None:
            if saved is not None:
                child_run_id = str(saved.decode_payload()["child_run_id"])
            else:
                child_run_id = await self._start_child(child_key, workflow_cls, payload, queue)
            async with self._storing():
                child_run: WorkflowRun | None = await self._manager.store.get_run(child_run_id)
            if child_run is None:
                raise WorkflowNotFoundError(f"Child workflow run {child_run_id!r} not found.")
            if child_run.status == "completed":
                return child_run.result
            if child_run.status not in ("failed", "cancelled"):
                raise self._suspension(waiting_child_id=child_run_id)
            # Saved, so that retrying the child on its own doesn't change this run's history.
            is_cancelled = child_run.status == "cancelled"
            outcome = "was cancelled" if is_cancelled else f"failed: {child_run.error}"
            failure = await self._record(
                "child_failed",
                failure_key,
                {
                    "error": f"Child workflow {child_run.name!r} ({child_run_id}) {outcome}",
                    "cancelled": is_cancelled,
                },
            )
        raise (WorkflowCancelledError if failure["cancelled"] else WorkflowError)(failure["error"])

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
        async with self._storing():
            await self._manager._start_child(
                workflow_cls, data, run_id=child_run_id, parent_run_id=self._run.id, queue=queue
            )
        await self._record("child", child_key, {"child_run_id": child_run_id})
        return child_run_id

    async def now(self, *, key: str | None = None) -> datetime:
        """Return a deterministic timestamp recorded in history on first invocation."""
        return karu_date.parse(await self._once("now", "now", key, lambda: self._now().isoformat()))

    async def uuid(self, *, key: str | None = None) -> str:
        """Return a deterministic UUID4 string recorded in history on first invocation."""
        generated: str = await self._once("uuid", "uuid", key, lambda: str(uuid.uuid4()))
        return generated
