"""Deterministic replay context for Karu durable workflows."""

from __future__ import annotations

import contextlib
import inspect
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from karu import date as karu_date
from karu._internal.protocols import NoOpTracer
from karu.workflow.types import (
    WorkflowCancelledError,
    WorkflowError,
    WorkflowEvent,
    WorkflowLeaseLostError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowTimeoutError,
    _SuspendWorkflowError,
    _TurnLostError,
)

__all__ = ["WorkflowContext"]


def _duration_seconds(duration: timedelta | float, *, label: str) -> float:
    seconds = duration.total_seconds() if isinstance(duration, timedelta) else float(duration)
    if isinstance(duration, bool) or not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{label} must be a non-negative finite duration (got {duration!r}).")
    return seconds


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
        self._used: set[tuple[str, str]] = set()

    @property
    def run(self) -> WorkflowRun:
        return self._run

    @property
    def run_id(self) -> str:
        return self._run.id

    @property
    def workflow_name(self) -> str:
        return self._run.name

    def _use_once(self, kind: str, key: str) -> None:
        """Reject a second operation under ``key``, which would silently replay the first one."""
        if (kind, key) in self._used:
            raise WorkflowError(
                f"Workflow {kind} {key!r} is used twice in {self._run.name!r}: give each {kind} "
                "its own name (in a loop, include the index)."
            )
        self._used.add((kind, key))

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

    async def step[T](self, name: str, fn: Callable[[], Any]) -> T:
        """Execute ``fn`` once and replay its cached JSON result on subsequent turns.

        Each step needs its own ``name``; a step that raised may be tried again under the same one.
        ``fn`` runs again if the worker dies before its result is saved, so make it safe to repeat.
        """
        step_name = name.strip()
        if not step_name:
            raise ValueError("Workflow step name must be a non-empty string.")
        self._use_once("step", step_name)
        try:
            result: T = await self._run_step(step_name, fn)
        except BaseException:
            self._used.discard(("step", step_name))
            raise
        return result

    async def _run_step(self, step_name: str, fn: Callable[[], Any]) -> Any:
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
        async with span_cm as span:
            try:
                raw = fn()
                value = await raw if inspect.isawaitable(raw) else raw
            except BaseException as exc:
                if span is not None:
                    span.record_exception(exc)
                raise
        event = await self._record("step", step_name, value)
        return event.decode_payload()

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
            found, payload = await self._manager.store.consume_signal(
                self._run.id, sig_name, event_key=event_key, lease_token=self._run.lease_token
            )
        except WorkflowLeaseLostError as exc:
            raise _TurnLostError(str(exc)) from exc
        if found:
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
