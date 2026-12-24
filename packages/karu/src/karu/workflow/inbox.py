"""Typed Inbox[T] signal channel for Karu durable workflows."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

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
        cleaned = signal_name.strip()
        if not cleaned:
            raise ValueError("Workflow inbox signal name must be a non-empty string.")
        self._ctx = ctx
        self._name = cleaned
        self._schema = schema
        self._adapter: TypeAdapter[Any] | None = TypeAdapter(schema) if schema is not None else None

    @property
    def name(self) -> str:
        return self._name

    @property
    def schema(self) -> type[T] | None:
        return self._schema

    def _validate(self, payload: Any) -> T:
        if self._adapter is not None:
            validated: T = self._adapter.validate_python(payload)
            return validated
        return payload

    async def receive(
        self,
        timeout: timedelta | float | None = None,
        *,
        key: str | None = None,
    ) -> T:
        """Wait durably for the next signal and validate it against ``schema`` if set."""
        raw = await self._ctx.wait_for_signal(self._name, timeout=timeout, key=key)
        return self._validate(raw)

    async def drain(self, *, key: str | None = None) -> list[T]:
        """Drain all currently pending signals without suspending (deterministic on replay)."""
        raw_items = await self._ctx._drain_signals(self._name, key=key)
        return [self._validate(item) for item in raw_items]
