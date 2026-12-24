"""Typed Inbox[T] signal channel for Karu durable workflows."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from karu._internal.json import encode_json_str
from karu.workflow.types import WorkflowError, clean_signal_name

if TYPE_CHECKING:
    from karu.workflow.engine import WorkflowContext

__all__ = ["Inbox"]


class Inbox[T]:
    """Typed signal channel bound to a single workflow signal name.

    ``receive()`` waits durably for the next signal (suspending if none is queued) and
    validates/coerces the payload through Pydantic when ``schema`` is provided.
    ``drain()`` consumes all currently pending signals without suspending and records
    the batch in deterministic replay history.
    """

    __slots__ = ("_adapter", "_ctx", "_name", "_schema")

    def __init__(
        self,
        ctx: WorkflowContext,
        signal_name: str,
        *,
        schema: type[T] | None = None,
    ) -> None:
        self._ctx = ctx
        self._name = clean_signal_name(signal_name)
        self._schema = schema
        self._adapter: TypeAdapter[Any] | None = TypeAdapter(schema) if schema is not None else None

    @property
    def name(self) -> str:
        return self._name

    @property
    def schema(self) -> type[T] | None:
        return self._schema

    def _validate(self, items: list[tuple[Any, tuple[tuple[str, str], ...]]]) -> list[T]:
        """Validate each payload; ``retry()`` drops the invalid ones, which are given by event."""
        if self._adapter is None:
            return [payload for payload, _ in items]
        valid: list[T] = []
        error: Exception | None = None
        invalid = WorkflowError(f"Workflow signal {self._name!r} has an invalid payload.")
        for payload, events in items:
            try:
                valid.append(self._adapter.validate_json(encode_json_str(payload)))
            except Exception as exc:
                error = error or exc
                invalid._undoes += events
        if error is not None:
            raise error from invalid
        return valid

    async def receive(
        self,
        timeout: timedelta | float | None = None,
        *,
        key: str | None = None,
    ) -> T:
        """Wait durably for the next signal and validate it against ``schema`` if set."""
        received = await self._ctx._receive_signal(self._name, timeout=timeout, key=key)
        return self._validate([received])[0]

    async def drain(self, *, key: str | None = None) -> list[T]:
        """Drain all currently pending signals without suspending (deterministic on replay)."""
        return self._validate(await self._ctx._drain_signals(self._name, key=key))
