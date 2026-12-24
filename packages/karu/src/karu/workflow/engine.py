"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import math
import uuid
from collections.abc import Callable, Generator, Hashable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NoReturn

from karu import dates as karu_date
from karu._internal.json import encode_json_str
from karu._internal.protocols import NoOpTracer
from karu.workflow.inbox import Inbox
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowTimeoutError,
    _SuspendWorkflowError,
    _TurnLostError,
    fatal,
)

__all__ = ["WorkflowContext"]


def _duration_seconds(duration: timedelta | float, *, label: str) -> float:
    seconds = duration.total_seconds() if isinstance(duration, timedelta) else float(duration)
    if isinstance(duration, bool) or not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{label} must be a non-negative finite duration (got {duration!r}).")
    return seconds


def _parse_backoff(
    backoff: float | timedelta | Sequence[float | timedelta] | None,
) -> tuple[float, ...]:
    if backoff is None:
        return ()
    if isinstance(backoff, (int, float, timedelta)):
        return (_duration_seconds(backoff, label="step backoff"),)
    if isinstance(backoff, (str, bytes, bytearray)) or not isinstance(backoff, Sequence):
        raise TypeError(
            "Step backoff must be a duration or sequence of durations "
            f"(got {type(backoff).__name__})."
        )
    return tuple(_duration_seconds(item, label="step backoff") for item in backoff)


def _backoff_for(schedule: tuple[float, ...], retry_index: int) -> float:
    if not schedule:
        return 0.0
    return schedule[min(retry_index, len(schedule) - 1)]


def _code_of(fn: Callable[[], Any]) -> Hashable:
    """What ``fn`` runs: equal for a lambda, partial or callable object that is built again."""
    while isinstance(fn, functools.partial):
        fn = fn.func
    return getattr(fn, "__code__", type(fn))


def _parse_iso(raw: str) -> datetime:
    return karu_date.parse(raw)


@dataclass(slots=True)
class _NameScope:
    """The names used by one step attempt or parallel group, and who that is (``owner``)."""

    ctx: WorkflowContext
    owner: tuple[Hashable, ...]
    outer: _NameScope | None
    names: set[tuple[str, str]] = field(default_factory=set)

    def is_within(self, owner: tuple[Hashable, ...]) -> bool:
        return self.owner == owner or (self.outer is not None and self.outer.is_within(owner))


_name_scope: ContextVar[_NameScope | None] = ContextVar("karu_workflow_name_scope", default=None)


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
        self._counters: dict[str, int] = {}
        self._used: set[tuple[str, str]] = set()
        self._freed: dict[tuple[str, str], tuple[Hashable, ...]] = {}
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

    def _scope(self) -> _NameScope | None:
        scope = _name_scope.get()
        return scope if scope is not None and scope.ctx is self else None

    def _use_once(self, kind: str, key: str) -> None:
        """Reject a second operation under ``key``, which would silently replay the first one."""
        scope = self._scope()
        freed_by = self._freed.get((kind, key))
        taken = freed_by is not None and (scope is None or not scope.is_within(freed_by))
        if taken or (kind, key) in self._used:
            raise WorkflowError(
                f"Workflow {kind} {key!r} is used twice in {self._run.name!r}: give each {kind} "
                "its own name (in a loop, include the index)."
            )
        self._used.add((kind, key))
        if scope is not None:
            scope.names.add((kind, key))

    @contextlib.contextmanager
    def _freeing_names_on_failure(self, *owner: Hashable) -> Generator[None]:
        """When the block raises, let another try by the same ``owner`` use its names again."""
        scope = _NameScope(self, owner, self._scope())
        token = _name_scope.set(scope)
        try:
            yield
        except BaseException:
            self._used -= scope.names
            self._freed.update(dict.fromkeys(scope.names, owner))
            raise
        finally:
            _name_scope.reset(token)
        if scope.outer is not None:
            scope.outer.names.update(scope.names)

    def _remember(self, kind: str, key: str, payload: Any) -> None:
        """Keep an event the store recorded with a signal read, for a retry within this turn."""
        self._history[(kind, key)] = WorkflowEvent(
            seq=0,
            run_id=self._run.id,
            kind=kind,
            key=key,
            payload_json=encode_json_str(payload),
            created_at=self._now_dt(),
        )

    def _next_key(self, prefix: str, explicit: str | None) -> str:
        if explicit is not None:
            cleaned = explicit.strip()
            if not cleaned:
                raise ValueError(f"Workflow {prefix} key must be a non-empty string.")
            return cleaned
        idx = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = idx
        return f"{prefix}:{idx}"

    def _now_dt(self) -> datetime:
        ts: datetime = self._manager._now()
        return ts

    async def _record(self, kind: str, key: str, payload: Any) -> WorkflowEvent:
        try:
            # One write at a time: parallel branches may share a test's single transaction.
            async with self._write_lock:
                event: WorkflowEvent = await self._manager.store.record_event(
                    self._run.id,
                    kind,
                    key,
                    payload,
                    lease_token=self._run.lease_token,
                    now=self._now_dt(),
                )
        except WorkflowLeaseLostError as exc:
            raise _TurnLostError(str(exc)) from exc
        self._history[(kind, key)] = event
        return event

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

        Each step needs its own ``name``; a step that raised may be tried again under the same one.
        ``fn`` runs again if the worker dies before its result is saved, so make it safe to repeat.
        """
        step_name = name.strip()
        if not step_name:
            raise ValueError("Workflow step name must be a non-empty string.")
        if isinstance(tries, bool) or not isinstance(tries, int) or tries < 1:
            raise ValueError(f"Step tries must be an integer >= 1 (got {tries!r}).")
        timeout_seconds = (
            _duration_seconds(timeout, label="step timeout") if timeout is not None else None
        )
        backoff_schedule = _parse_backoff(backoff)

        with self._freeing_names_on_failure("step", step_name):
            self._use_once("step", step_name)
            result: T = await self._run_step(
                step_name, fn, tries=tries, backoff=backoff_schedule, timeout=timeout_seconds
            )
        return result

    async def _run_step(
        self,
        step_name: str,
        fn: Callable[[], Any],
        *,
        tries: int,
        backoff: tuple[float, ...],
        timeout: float | None,
    ) -> Any:
        cached = self._history.get(("step", step_name))
        if cached is not None:
            return cached.decode_payload()
        tracer = self._manager._tracer()
        span_cm: Any = (
            contextlib.nullcontext(None)
            if isinstance(tracer, NoOpTracer)
            else tracer.start_span(
                "workflow.step",
                {
                    "karu.workflow.name": self._run.name,
                    "karu.workflow.run_id": self._run.id,
                    "karu.workflow.step": step_name,
                },
            )
        )
        value: Any = None
        async with span_cm as span:
            attempts = 0
            try:
                for attempt in range(1, tries + 1):
                    attempts = attempt
                    try:
                        with self._freeing_names_on_failure("step", step_name):
                            raw = fn()
                            if inspect.isawaitable(raw):
                                value = (
                                    await asyncio.wait_for(raw, timeout=timeout)
                                    if timeout is not None
                                    else await raw
                                )
                            else:
                                value = raw
                    except _SuspendWorkflowError:
                        raise
                    except Exception as exc:
                        if isinstance(exc, (FatalStepError, WorkflowCancelledError)) or (
                            attempt >= tries
                        ):
                            raise
                        delay = _backoff_for(backoff, attempt - 1)
                        if delay > 0.0:
                            await asyncio.sleep(delay)
                        if not await self._manager._still_holds(self._run):
                            raise _TurnLostError(
                                f"Another worker took over workflow run {self._run.id!r}."
                            ) from exc
                    else:
                        break
            except _SuspendWorkflowError:
                raise
            except BaseException as exc:
                if span is not None:
                    span.set_attribute("karu.workflow.step.attempts", attempts)
                    span.record_exception(exc)
                raise
            else:
                if span is not None:
                    span.set_attribute("karu.workflow.step.attempts", attempts)

        event = await self._record("step", step_name, value)
        return event.decode_payload()

    async def parallel(
        self,
        *branches: Callable[[], Any] | tuple[str, Callable[[], Any]],
    ) -> list[Any]:
        """Run leaf branch callables concurrently, caching each branch for deterministic replay."""
        if not branches:
            return []
        group_key = self._next_key("parallel", None)
        resolved: list[tuple[str, Callable[[], Any]]] = []
        seen_names: set[str] = set()
        for idx, branch in enumerate(branches):
            if (
                isinstance(branch, tuple)
                and len(branch) == 2
                and isinstance(branch[0], str)
                and callable(branch[1])
            ):
                branch_name = branch[0].strip()
                if not branch_name:
                    raise ValueError("Workflow parallel branch name must be a non-empty string.")
                branch_key = f"{group_key}:name:{branch_name}"
                branch_fn = branch[1]
            elif callable(branch):
                branch_name = f"{group_key}:branch_{idx}"
                branch_key = branch_name
                branch_fn = branch
            else:
                raise TypeError(
                    "ctx.parallel() expects zero-arg callables or (name, callable) tuples."
                )
            if branch_name in seen_names:
                raise ValueError(f"Duplicate parallel branch name {branch_name!r}.")
            seen_names.add(branch_name)
            resolved.append((branch_key, branch_fn))

        async def _run_branch(branch_key: str, branch_fn: Callable[[], Any]) -> Any:
            cached = self._history.get(("step", branch_key))
            if cached is not None:
                return cached.decode_payload()
            try:
                raw = branch_fn()
                value = await raw if inspect.isawaitable(raw) else raw
            except _SuspendWorkflowError as exc:
                raise WorkflowError(
                    f"Parallel branch {branch_key!r} cannot suspend; use leaf step callables."
                ) from exc
            event = await self._record("step", branch_key, value)
            return event.decode_payload()

        # The same branches tried again have the same code; another group does not.
        group = ((key.removeprefix(group_key), _code_of(fn)) for key, fn in resolved)
        with self._freeing_names_on_failure("parallel", *group):
            for branch_key, _ in resolved:
                self._use_once("step", branch_key)
            tasks = [asyncio.create_task(_run_branch(k, fn)) for k, fn in resolved]
            try:
                results = await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
        return list(results)

    def inbox[T](self, signal_name: str, schema: type[T] | None = None) -> Inbox[T]:
        """Return a typed ``Inbox[T]`` channel bound to ``signal_name``."""
        return Inbox(self, signal_name, schema=schema)

    async def _drain_signals(self, signal_name: str, *, key: str | None = None) -> list[Any]:
        drain_key = self._next_key(f"signal_drain:{signal_name}", key)
        self._use_once("signal_drain", drain_key)
        cached = self._history.get(("signal_drain", drain_key))
        if cached is not None:
            return list(cached.decode_payload())
        try:
            async with self._write_lock:
                items: list[Any] = await self._manager.store.drain_signals(
                    self._run.id,
                    signal_name,
                    event_key=drain_key,
                    lease_token=self._run.lease_token,
                )
        except WorkflowLeaseLostError as exc:
            raise _TurnLostError(str(exc)) from exc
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
        sig_name = signal_name.strip()
        if not sig_name:
            raise ValueError("Workflow signal name must be a non-empty string.")
        ttl_seconds = _duration_seconds(ttl, label="claim token ttl")
        if ttl_seconds <= 0.0:
            raise ValueError(f"claim token ttl must be positive (got {ttl!r}).")
        token_key = self._next_key(f"claim_token:{sig_name}", key)
        self._use_once("claim_token", token_key)
        cached = self._history.get(("claim_token", token_key))
        if cached is not None:
            return str(cached.decode_payload())
        keys = self._manager._claim_sign_keys()
        expires_at = self._now_dt() + timedelta(seconds=ttl_seconds)
        token = sign_claim_token(self._run.id, sig_name, expires_at, keys)
        await self._record("claim_token", token_key, token)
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
        sig_name = signal_name.strip()
        if not sig_name:
            raise ValueError("Workflow signal name must be a non-empty string.")
        ttl_seconds = _duration_seconds(ttl, label="resume link ttl")
        if ttl_seconds <= 0.0:
            raise ValueError(f"resume link ttl must be positive (got {ttl!r}).")
        url_key = self._next_key(f"resume_url:{sig_name}", key)
        self._use_once("resume_url", url_key)
        cached = self._history.get(("resume_url", url_key))
        if cached is not None:
            return str(cached.decode_payload())
        expires_at = self._now_dt() + timedelta(seconds=ttl_seconds)
        url = self._manager._resume_url(self._run.id, sig_name, value, expires_at, label=label)
        await self._record("resume_url", url_key, url)
        return url

    async def sleep(self, duration: timedelta | float, *, key: str | None = None) -> None:
        """Suspend the workflow durably until ``duration`` has elapsed on the app clock."""
        step_key = self._next_key("sleep", key)
        self._use_once("sleep", step_key)
        cached = self._history.get(("sleep", step_key))
        if cached is not None:
            wake_at = _parse_iso(str(cached.decode_payload()["wake_at"]))
        else:
            seconds = _duration_seconds(duration, label="sleep duration")
            wake_at = self._now_dt() + timedelta(seconds=seconds)
            await self._record("sleep", step_key, {"wake_at": wake_at.isoformat()})
        if self._now_dt() < wake_at:
            raise _SuspendWorkflowError(wake_at=wake_at)

    async def wait_for_signal(
        self,
        name: str,
        *,
        timeout: timedelta | float | None = None,
        key: str | None = None,
    ) -> Any:
        """Wait durably for an external signal ``name``, optionally raising on timeout."""
        sig_name = name.strip()
        if not sig_name:
            raise ValueError("Workflow signal name must be a non-empty string.")
        event_key = self._next_key(f"signal:{sig_name}", key)

        self._use_once("signal", event_key)
        cached = self._history.get(("signal", event_key))
        if cached is not None:
            data = cached.decode_payload()
            if data.get("timed_out"):
                raise WorkflowTimeoutError(f"Workflow signal {sig_name!r} timed out.")
            return data.get("payload")

        deadline: datetime | None = None
        if timeout is not None:
            deadline_event = self._history.get(("signal_deadline", event_key))
            if deadline_event is not None:
                deadline = _parse_iso(str(deadline_event.decode_payload()["deadline"]))
            else:
                seconds = _duration_seconds(timeout, label="signal timeout")
                deadline = self._now_dt() + timedelta(seconds=seconds)
                await self._record("signal_deadline", event_key, {"deadline": deadline.isoformat()})

        try:
            async with self._write_lock:
                found, payload = await self._manager.store.consume_signal(
                    self._run.id, sig_name, event_key=event_key, lease_token=self._run.lease_token
                )
        except WorkflowLeaseLostError as exc:
            raise _TurnLostError(str(exc)) from exc
        if found:
            self._remember("signal", event_key, {"timed_out": False, "payload": payload})
            return payload

        if deadline is not None and self._now_dt() >= deadline:
            await self._record("signal", event_key, {"timed_out": True, "payload": None})
            raise WorkflowTimeoutError(f"Workflow signal {sig_name!r} timed out.")

        raise _SuspendWorkflowError(wake_at=deadline, waiting_signal=sig_name)

    async def child(
        self,
        workflow_cls: type[Any] | str,
        payload: Mapping[str, Any] | None = None,
        *,
        key: str | None = None,
        queue: str | None = None,
    ) -> Any:
        """Start a durable child workflow and suspend until it reaches a terminal state."""
        child_key = self._next_key("child", key)
        self._use_once("child", child_key)
        cached = self._history.get(("child", child_key))
        if cached is not None:
            child_run_id = str(cached.decode_payload()["child_run_id"])
        else:
            # A fixed id, so a turn repeated after a crash finds the child it already started.
            child_run_id = uuid.uuid5(uuid.NAMESPACE_OID, f"{self._run.id}:{child_key}").hex
            await self._manager._start_child(
                workflow_cls, payload, run_id=child_run_id, parent_run_id=self._run.id, queue=queue
            )
            await self._record("child", child_key, {"child_run_id": child_run_id})

        child_run = await self._manager.store.get_run(child_run_id)
        if child_run is None:
            raise WorkflowNotFoundError(f"Child workflow run {child_run_id!r} not found.")
        if child_run.status == "completed":
            return child_run.result
        if child_run.status == "cancelled":
            raise WorkflowCancelledError(
                f"Child workflow {child_run.name!r} ({child_run_id}) was cancelled."
            )
        if child_run.status == "failed":
            raise WorkflowError(
                f"Child workflow {child_run.name!r} ({child_run_id}) failed: "
                f"{child_run.error or 'unknown error'}"
            )
        raise _SuspendWorkflowError(waiting_child_id=child_run_id)

    async def now(self, *, key: str | None = None) -> datetime:
        """Return a deterministic timestamp recorded in history on first invocation."""
        now_key = self._next_key("now", key)
        self._use_once("now", now_key)
        cached = self._history.get(("now", now_key))
        if cached is not None:
            return _parse_iso(str(cached.decode_payload()))
        ts = self._now_dt()
        await self._record("now", now_key, ts.isoformat())
        return ts

    async def uuid(self, *, key: str | None = None) -> str:
        """Return a deterministic UUID4 string recorded in history on first invocation."""
        uuid_key = self._next_key("uuid", key)
        self._use_once("uuid", uuid_key)
        cached = self._history.get(("uuid", uuid_key))
        if cached is not None:
            return str(cached.decode_payload())
        generated = str(uuid.uuid4())
        await self._record("uuid", uuid_key, generated)
        return generated
