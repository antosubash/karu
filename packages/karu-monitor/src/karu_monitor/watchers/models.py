"""Opt-in ORM model lifecycle watcher (off by default via ``monitor.watch_models``)."""

from __future__ import annotations

from typing import Any

from karu.orm.events import Created, Deleted, Restored, Updated

from karu_monitor.models import MonitorBase
from karu_monitor.privacy import family_hash_of
from karu_monitor.recorder import PendingEntry, ensure_batch, is_recording_paused

__all__ = ["MODEL_EVENTS", "on_model_event"]

MODEL_EVENTS: tuple[type[Any], ...] = (Created, Updated, Deleted, Restored)


def on_model_event(event: Any) -> None:  # noqa: ANN401
    """Record an ORM model mutation (class + PK only; never stores raw field values)."""
    if is_recording_paused():
        return
    instance = getattr(event, "model", None)
    if instance is None or isinstance(instance, MonitorBase):
        return
    batch = ensure_batch()
    if batch is None:
        return
    action = type(event).__name__.lower()
    model_name = type(instance).__qualname__
    pk = getattr(instance, "id", None)
    batch.add(
        PendingEntry(
            type="model",
            summary=f"{model_name}.{action}" + (f" #{pk}" if pk is not None else ""),
            status=action,
            family_hash=family_hash_of("model", model_name, action),
            tags=[f"model:{model_name}", f"action:{action}"],
            content={
                "model": f"{type(instance).__module__}.{model_name}",
                "action": action,
                "id": str(pk) if pk is not None else None,
            },
        )
    )
