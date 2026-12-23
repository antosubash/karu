"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, NoReturn

from karu import date as karu_date
from karu._internal.protocols import NoOpTracer
from karu.workflow.inbox import Inbox
from karu.workflow.tokens import sign_claim_token
from karu.workflow.types import (
    FatalStepError,
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowTimeoutError,
    _SuspendWorkflowError,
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


def _parse_iso(raw: str) -> datetime:
    return karu_date.parse(raw)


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

    @property
    def run(self) -> WorkflowRun:
        return self._run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def workflow_name(self) -> str:
        return self._run.name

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
        event: WorkflowEvent = await self._manager.store.record_event(
            self._run.id, kind, key, payload, now=self._now_dt()
        )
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
        """Execute ``fn`` once (with optional retries/timeout) and replay its cached result."""
        step_name = name.strip()
        if not step_name:
            raise ValueError("Workflow step name must be a non-empty string.")
        if isinstance(tries, bool) or not isinstance(tries, int) or tries < 1:
            raise ValueError(f"Step tries must be an integer >= 1 (got {tries!r}).")
        timeout_seconds = (
            _duration_seconds(timeout, label="step timeout") if timeout is not None else None
        )
        backoff_schedule = _parse_backoff(backoff)

        cached = self._history.get(("step", step_name))
        if cached is not None:
            res: T = cached.decode_payload()
            return res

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
                        raw = fn()
                        if inspect.isawaitable(raw):
                            value = (
                                await asyncio.wait_for(raw, timeout=timeout_seconds)
                                if timeout_seconds is not None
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
                        delay = _backoff_for(backoff_schedule, attempt - 1)
                        if delay > 0.0:
                            await asyncio.sleep(delay)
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
        decoded: T = event.decode_payload()
        return decoded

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
        cached = self._history.get(("signal_drain", drain_key))
        if cached is not None:
            return list(cached.decode_payload())
        items = await self._manager.store.drain_signals(self._run.id, signal_name)
        event = await self._record("signal_drain", drain_key, items)
        return list(event.decode_payload())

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
        cached = self._history.get(("claim_token", token_key))
        if cached is not None:
            return str(cached.decode_payload())
        keys = self._manager._claim_sign_keys()
        expires_at = self._now_dt() + timedelta(seconds=ttl_seconds)
        token = sign_claim_token(self._run.id, sig_name, expires_at, keys)
        await self._record("claim_token", token_key, token)
        return token

    async def sleep(self, duration: timedelta | float, *, key: str | None = None) -> None:
        """Suspend the workflow durably until ``duration`` has elapsed on the app clock."""
        step_key = self._next_key("sleep", key)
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

        found, payload = await self._manager.store.consume_signal(self._run.id, sig_name)
        if found:
            recorded = await self._record(
                "signal", event_key, {"timed_out": False, "payload": payload}
            )
            return recorded.decode_payload().get("payload")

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
        cached = self._history.get(("child", child_key))
        if cached is not None:
            child_run_id = str(cached.decode_payload()["child_run_id"])
        else:
            child_run_id = await self._manager.start(
                workflow_cls,
                payload,
                parent_run_id=self._run.id,
                queue=queue,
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
        cached = self._history.get(("now", now_key))
        if cached is not None:
            return _parse_iso(str(cached.decode_payload()))
        ts = self._now_dt()
        await self._record("now", now_key, ts.isoformat())
        return ts

    async def uuid(self, *, key: str | None = None) -> str:
        """Return a deterministic UUID4 string recorded in history on first invocation."""
        uuid_key = self._next_key("uuid", key)
        cached = self._history.get(("uuid", uuid_key))
        if cached is not None:
            return str(cached.decode_payload())
        generated = str(uuid.uuid4())
        await self._record("uuid", uuid_key, generated)
        return generated
