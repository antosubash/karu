"""Queued event listeners: JSON event (de)serialization, allowlisted job, and wiring."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any

from karu._internal.callables import await_if_needed
from karu._internal.checks import positive_seconds
from karu._internal.payload import check_payload, from_payload, to_payload
from karu._internal.scope import require_app
from karu.event.dispatcher import event_type_name
from karu.event.dispatcher import queued_listener_name as _queued_listener_name
from karu.queue.connections import BUILTIN_QUEUE_CONNECTIONS
from karu.queue.contracts import UnknownJobError

__all__ = [
    "QueuedEventJob",
    "validate_queued_listeners",
    "wire_queued_events",
]


def validate_queued_listeners(
    listeners: Any, queue_connections: Mapping[str, Any], errors: list[Exception]
) -> None:
    """Fail fast when a queued listener names a queue connection that does not exist."""
    known = BUILTIN_QUEUE_CONNECTIONS | set(queue_connections)
    for reg in listeners:
        _validate_listener_options(reg, errors)
        conn = reg.connection
        if reg.queued and conn is not None and conn not in known:
            errors.append(
                ValueError(
                    f"Queued listener {_queued_listener_name(reg)!r} uses unknown queue "
                    f"connection {conn!r}; known connections: {sorted(known)}."
                )
            )


def _validate_listener_options(reg: Any, errors: list[Exception]) -> None:
    tries, timeout = reg.tries, reg.timeout
    bad: list[str] = []
    if tries is not None and (not isinstance(tries, int) or tries < 1):
        bad.append(f"tries must be an int >= 1 (got {tries!r})")
    if timeout is not None:
        try:
            positive_seconds("timeout", timeout)
        except ValueError as exc:
            bad.append(str(exc))
    if bad:
        name = _queued_listener_name(reg)
        errors.append(ValueError(f"Queued listener {name!r}: " + "; ".join(bad) + "."))


def _find_event_type(registered: type[Any], name: str | None) -> type[Any]:
    """Return the listener's event type, or the subclass of it that was dispatched.

    Only classes that are already imported count, so a payload can't make the worker load code.
    """
    if name is None:
        return registered
    pending = [registered]
    while pending:
        event_type = pending.pop()
        if event_type_name(event_type) == name:
            return event_type
        # A slotted dataclass is created twice, so the later of two equal names is the real one.
        pending.extend(event_type.__subclasses__())
    raise UnknownJobError(
        f"Unknown event {name!r}: the worker hasn't imported a subclass of "
        f"{event_type_name(registered)!r} with that name."
    )


def _stored_event_type(registered: type[Any], dispatched: type[Any]) -> str | None:
    """Return the name to store for an event's class; None when it is the listener's own."""
    if dispatched is not registered:
        # ``Event[int]`` exists only where some code evaluated it, so store ``Event`` instead.
        generic = getattr(dispatched, "__pydantic_generic_metadata__", {}).get("origin")
        dispatched = generic or dispatched
    return None if dispatched is registered else event_type_name(dispatched)


@dataclass
class QueuedEventJob:
    """Allowlisted JSON-only job wrapper dispatching registered queued event listeners.

    Only ``listener_name``, ``event_data`` and ``event_type`` are serialized. ``event_type`` names
    the event's class when that is a subclass of the one the listener is registered for. On the
    dispatching side the instance also carries the original ``listener`` and ``event`` (for
    ``QueueFake`` assertions) plus the listener's ``tries``/``backoff``/``timeout`` overrides.
    """

    __karu_job_name__ = "karu.event.queued_listener"
    after_commit = True

    listener_name: str
    event_data: dict[str, Any]
    event_type: str | None = None
    tries: int = dc_field(default=3, kw_only=True, repr=False, compare=False)
    backoff: float | tuple[float, ...] = dc_field(
        default=(1.0, 5.0, 30.0), kw_only=True, repr=False, compare=False
    )
    timeout: float | None = dc_field(default=None, kw_only=True, repr=False, compare=False)
    listener: Any = dc_field(default=None, kw_only=True, repr=False, compare=False)
    event: Any = dc_field(default=None, kw_only=True, repr=False, compare=False)

    def to_payload(self) -> dict[str, Any]:
        return {
            "listener_name": self.listener_name,
            "event_data": dict(self.event_data),
            "event_type": self.event_type,
        }

    async def handle(self) -> None:
        app = require_app("karu.event.queued_listener")
        matched = next(
            (
                reg
                for reg in app.events.registrations()
                if reg.queued and _queued_listener_name(reg) == self.listener_name
            ),
            None,
        )
        if matched is None:
            raise UnknownJobError(
                f"Unknown queued event listener {self.listener_name!r}; refusing to execute."
            )
        event_type = _find_event_type(matched.event_type, self.event_type)
        event_obj = from_payload(event_type, self.event_data)
        await await_if_needed(matched.handler(event_obj))


def wire_queued_events(app: Any) -> None:
    """Bind app.events.queue_dispatch to enqueue allowlisted JSON event listener jobs."""

    async def _dispatch_queued(reg: Any, event: Any) -> Any:
        listener_name = _queued_listener_name(reg)
        overrides = {
            key: value
            for key in ("tries", "backoff", "timeout")
            if (value := getattr(reg, key, None)) is not None
        }
        event_data = to_payload(event)
        try:
            check_payload(type(event), event_data)
        except TypeError as exc:
            name = type(event).__qualname__
            raise TypeError(f"Event {name!r} can't be queued: {exc}") from None
        job_obj = QueuedEventJob(
            listener_name=listener_name,
            event_data=event_data,
            event_type=_stored_event_type(reg.event_type, type(event)),
            listener=reg.handler,
            event=event,
            **overrides,
        )
        return await app.queue.dispatch(
            job_obj,
            queue=reg.queue,
            connection=reg.connection,
            after_commit=False,
        )

    app.events.set_queue_dispatch(_dispatch_queued)
