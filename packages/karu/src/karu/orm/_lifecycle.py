"""Send the events of models, and call their hook methods, while a session saves them."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import Session
from sqlalchemy.util import await_only

from karu.orm import events
from karu.orm.model import Model, SoftDeletes

__all__ = ["Changes"]

#: For each kind of change: the hook methods and events before and after it.
_STEPS: dict[str, tuple[tuple[str, type[Any], type[Any]], ...]] = {
    "create": (
        ("create", events.Creating, events.Created),
        ("save", events.Saving, events.Saved),
    ),
    "update": (
        ("update", events.Updating, events.Updated),
        ("save", events.Saving, events.Saved),
    ),
    "delete": (("delete", events.Deleting, events.Deleted),),
    "restore": (("restore", events.Restoring, events.Restored),),
}


class Changes:
    """The changes that one flush of a session saves."""

    def __init__(self) -> None:
        self._kinds: dict[Model, str] = {}

    def before_flush(self, session: Session) -> None:
        """Announce what is about to be saved. A listener may change or add models."""
        self._kinds.clear()
        while found := {m: kind for m, kind in _find(session) if m not in self._kinds}:
            self._kinds.update(found)
            for model, kind in found.items():
                _announce(model, kind)

    def before_delete(self, model: Model) -> None:
        """Announce a row that is deleted because a relation let go of it."""
        if model not in self._kinds:
            self._kinds[model] = "delete"
            _announce(model, "delete")

    def after_flush(self) -> None:
        saved = dict(self._kinds)
        self._kinds.clear()
        for model, kind in saved.items():
            for name, _before, after in _STEPS[kind]:
                await_only(events.fire_hook(model, f"after_{name}", after(model)))


def _announce(model: Model, kind: str) -> None:
    for name, before, _after in _STEPS[kind]:
        await_only(events.fire_hook(model, f"before_{name}", before(model)))


def _find(session: Session) -> Iterator[tuple[Model, str]]:
    for model in session.new:
        if isinstance(model, Model):
            yield model, "create"
    for model in session.dirty:
        if isinstance(model, Model) and session.is_modified(model, include_collections=False):
            yield model, _kind_of_update(model)
    for model in session.deleted:
        if isinstance(model, Model):
            yield model, "delete"


def _kind_of_update(model: Model) -> str:
    if isinstance(model, SoftDeletes):
        moment = inspect(model).attrs.deleted_at.history
        if moment.added and moment.added != moment.deleted:
            return "restore" if moment.added[0] is None else "delete"
    return "update"
