"""Send the events of models, and call their hook methods, while a session saves them."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import RelationshipDirection, Session
from sqlalchemy.util import await_only

from karu.orm import events
from karu.orm.model import Model, SoftDeletes

__all__ = ["Changes"]

#: For each kind of change: the hook methods and events before and after it. A model can have more
#: than one kind. They are sent in this order, so that a deletion is always the last news of a row.
_STEPS: dict[str, tuple[tuple[str, type[Any], type[Any]], ...]] = {
    "create": (
        ("create", events.Creating, events.Created),
        ("save", events.Saving, events.Saved),
    ),
    "restore": (("restore", events.Restoring, events.Restored),),
    "update": (
        ("update", events.Updating, events.Updated),
        ("save", events.Saving, events.Saved),
    ),
    "delete": (("delete", events.Deleting, events.Deleted),),
}


class Changes:
    """The changes that one flush of a session saves."""

    def __init__(self) -> None:
        self._found: dict[Model, set[str]] = {}

    def before_flush(self, session: Session) -> None:
        """Announce what is about to be saved. A listener may change, add or remove models."""
        announced: dict[Model, set[str]] = {}
        while True:
            self._found = _find(session)
            new = [
                (model, kind)
                for model, kinds in self._found.items()
                for kind in _STEPS
                if kind in kinds - announced.get(model, set())
            ]
            if not new:
                return
            for model, kind in new:
                announced.setdefault(model, set()).add(kind)
                _announce(model, kind)

    def found(self) -> dict[Model, set[str]]:
        """Return the models that the running flush saves, and what happens to each one."""
        return self._found

    def before_delete(self, model: Model) -> None:
        """Announce a row that only the flush itself found to be deleted with its parent."""
        if "delete" not in self._found.get(model, ()):
            self._found[model] = {"delete"}
            _announce(model, "delete")

    def after_flush(self) -> None:
        saved, self._found = self._found, {}
        for model, kinds in saved.items():
            for kind in (kind for kind in _STEPS if kind in kinds):
                for name, _before, after in _STEPS[kind]:
                    await_only(events.fire_hook(model, f"after_{name}", after(model)))


def _announce(model: Model, kind: str) -> None:
    for name, before, _after in _STEPS[kind]:
        await_only(events.fire_hook(model, f"before_{name}", before(model)))


def _find(session: Session) -> dict[Model, set[str]]:
    """Return the models that a flush would save now, and what happens to each one."""
    found: dict[Model, set[str]] = {}
    changed = [model for model in session.dirty if isinstance(model, Model)]
    for model in session.new:
        if isinstance(model, Model):
            found[model] = {"create"}
    for parent in (*found, *changed):
        for child in _moved_children(parent):
            if child in session and inspect(child).persistent:
                found.setdefault(child, set()).add("update")
    for model in changed:
        if kinds := _kinds_of_change(model):
            found.setdefault(model, set()).update(kinds)
    for model in found:
        state: Any = inspect(model)
        if state.persistent and state.mapper._is_orphan(state):  # as the flush itself decides
            found[model] = {"delete"}
    for model in session.deleted:
        if isinstance(model, Model):
            found[model] = {"delete"}
    return found


def _kinds_of_change(model: Model) -> set[str]:
    """Compare the values that are stored in the row of ``model`` itself."""
    state: Any = inspect(model)
    own = [attr.key for attr in state.mapper.column_attrs]
    own += [
        r.key for r in state.mapper.relationships if r.direction is RelationshipDirection.MANYTOONE
    ]
    changed = {key for key in own if state.attrs[key].history.has_changes()}
    kinds: set[str] = set()
    if isinstance(model, SoftDeletes) and "deleted_at" in changed:
        changed.remove("deleted_at")
        kinds.add("restore" if model.deleted_at is None else "delete")
    return kinds | {"update"} if changed else kinds


def _moved_children(parent: Model) -> Iterator[Model]:
    """Return the models whose foreign key changes because a list of ``parent`` did."""
    state: Any = inspect(parent)
    for relation in state.mapper.relationships:
        if relation.direction is RelationshipDirection.ONETOMANY and not relation.viewonly:
            history = state.attrs[relation.key].history
            yield from (m for m in (*history.added, *history.deleted) if isinstance(m, Model))
