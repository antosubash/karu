"""Queued event listeners: JSON event (de)serialization, allowlisted job, and wiring."""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any, get_type_hints

from karu._internal.json import decode_json, encode_json
from karu._internal.scope import require_app
from karu.event.dispatcher import queued_listener_name as _queued_listener_name
from karu.queue.contracts import UnknownJobError

BUILTIN_QUEUE_CONNECTIONS = frozenset({"sync", "database", "redis", "sqs", "discard", "memory"})

__all__ = [
    "BUILTIN_QUEUE_CONNECTIONS",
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
        conn = getattr(reg, "connection", None)
        if getattr(reg, "queued", False) and conn is not None and conn not in known:
            errors.append(
                ValueError(
                    f"Queued listener {_queued_listener_name(reg)!r} uses unknown queue "
                    f"connection {conn!r}; known connections: {sorted(known)}."
                )
            )


def _validate_listener_options(reg: Any, errors: list[Exception]) -> None:
    tries, timeout = getattr(reg, "tries", None), getattr(reg, "timeout", None)
    bad: list[str] = []
    if tries is not None and (not isinstance(tries, int) or tries < 1):
        bad.append(f"tries must be an int >= 1 (got {tries!r})")
    if timeout is not None and (not isinstance(timeout, (int, float)) or timeout <= 0):
        bad.append(f"timeout must be > 0 seconds (got {timeout!r})")
    if bad:
        name = _queued_listener_name(reg)
        errors.append(ValueError(f"Queued listener {name!r}: " + "; ".join(bad) + "."))


def _serialize_event(event: Any) -> dict[str, Any]:
    if hasattr(event, "to_payload") and callable(event.to_payload):
        raw: Any = event.to_payload()
    elif dataclasses.is_dataclass(event) and not isinstance(event, type):
        raw = {f.name: getattr(event, f.name) for f in dataclasses.fields(event)}
    elif hasattr(event, "model_dump") and callable(event.model_dump):
        raw = event.model_dump(mode="json")
    elif isinstance(event, Mapping):
        raw = dict(event)
    elif hasattr(event, "__dict__"):
        raw = {k: v for k, v in vars(event).items() if not k.startswith("_") and not callable(v)}
    else:
        raise TypeError(f"Cannot JSON-serialize queued event of type {type(event).__qualname__}.")
    decoded = decode_json(encode_json(dict(raw)))
    if not isinstance(decoded, dict):
        raise ValueError("Queued event payload must serialize to a JSON object.")
    return decoded


def _deserialize_event(event_type: type[Any], data: Mapping[str, Any]) -> Any:
    from karu.queue._job_serde import coerce_value as _coerce_value

    if hasattr(event_type, "from_payload") and callable(event_type.from_payload):
        return event_type.from_payload(dict(data))
    if hasattr(event_type, "model_validate") and callable(event_type.model_validate):
        return event_type.model_validate(dict(data))
    if event_type is dict:
        return dict(data)
    if dataclasses.is_dataclass(event_type):
        try:
            hints = get_type_hints(event_type)
        except Exception:
            hints = {}
        kwargs: dict[str, Any] = {}
        for field in dataclasses.fields(event_type):
            if field.name in data:
                kwargs[field.name] = _coerce_value(data[field.name], hints.get(field.name))
        return event_type(**kwargs)
    return event_type(**dict(data))


@dataclass
class QueuedEventJob:
    """Allowlisted JSON-only job wrapper dispatching registered queued event listeners.

    Only ``listener_name`` and ``event_data`` are serialized. On the dispatching side the
    instance also carries the original ``listener`` and ``event`` (for ``QueueFake``
    assertions) plus the listener's ``tries``/``backoff``/``timeout`` overrides.
    """

    __karu_job_name__ = "karu.event.queued_listener"
    queue = "default"
    after_commit = True

    listener_name: str
    event_data: dict[str, Any]
    tries: int = dc_field(default=3, kw_only=True, repr=False, compare=False)
    backoff: float | tuple[float, ...] = dc_field(
        default=(1.0, 5.0, 30.0), kw_only=True, repr=False, compare=False
    )
    timeout: float = dc_field(default=60.0, kw_only=True, repr=False, compare=False)
    listener: Any = dc_field(default=None, kw_only=True, repr=False, compare=False)
    event: Any = dc_field(default=None, kw_only=True, repr=False, compare=False)

    def to_payload(self) -> dict[str, Any]:
        return {"listener_name": self.listener_name, "event_data": dict(self.event_data)}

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
        event_obj = _deserialize_event(matched.event_type, self.event_data)
        result = matched.handler(event_obj)
        if inspect.isawaitable(result):
            await result


def wire_queued_events(app: Any) -> None:
    """Bind app.events.queue_dispatch to enqueue allowlisted JSON event listener jobs."""

    async def _dispatch_queued(reg: Any, event: Any) -> Any:
        listener_name = _queued_listener_name(reg)
        payload = _serialize_event(event)
        overrides = {
            key: value
            for key in ("tries", "backoff", "timeout")
            if (value := getattr(reg, key, None)) is not None
        }
        job_obj = QueuedEventJob(
            listener_name=listener_name,
            event_data=payload,
            listener=reg.handler,
            event=event,
            **overrides,
        )
        return await app.queue.dispatch(
            job_obj,
            queue=reg.queue,
            connection=getattr(reg, "connection", None),
            after_commit=False,
        )

    app.events.set_queue_dispatch(_dispatch_queued)
