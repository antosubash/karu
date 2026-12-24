"""Find the records whose ``__search_relations__`` a flush changes, so they are indexed again.

The rows that reach a changed record are read before the flush, which finds the ones that lose
it, and after it, which finds the ones that gain it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.util import await_only

from karu._internal.scope import current_unit
from karu.orm.events import is_muted
from karu.orm.session import ModelSession
from karu.search._models import (
    changed_relations,
    given_from_the_other_side,
    owner_keys,
    search_relations,
)
from karu.search.manager import is_syncing_disabled

__all__ = ["watch_relations"]

#: The models of an app with their relation paths, and what to call with the rows to index again.
type Watched = tuple[tuple[tuple[type[Any], tuple[Any, ...]], ...], Callable[..., Any]]

_PENDING = "karu.search.relations"


def watch_relations(app: Any, resync: Callable[[Any, type[Any], list[Any]], Any]) -> None:
    """Call ``resync(session, model_cls, identities)`` for the rows whose relations change."""
    steps: dict[tuple[type[Any], tuple[Any, ...]], None] = {}
    for model_cls in app._searchable_models:
        for path in search_relations(model_cls):
            steps.update(dict.fromkeys((model_cls, path[: end + 1]) for end in range(len(path))))
    app._search_watched = (tuple(steps), resync) if steps else None


def _current() -> Watched | None:
    unit = current_unit()
    if unit is None or is_syncing_disabled():
        return None
    return getattr(unit.app, "_search_watched", None)


def _collect(session: Any, steps: Any) -> list[tuple[type[Any], tuple[Any, ...], list[Any]]]:
    """List ``(model, path, records)``: the records that ``path`` leads to and that change."""
    saved = [r for r in session.changes.found() if not is_muted(type(r))]
    holders = [r for r in (*session.new, *session.dirty) if not is_muted(type(r))]
    collected = []
    for model_cls, path in steps:
        relation = path[-1]
        target = relation.mapper.class_
        if records := [r for r in saved if isinstance(r, target)]:
            collected.append((model_cls, path, records))
        # A record that was given other related records changes what its owners index.
        records = [r for r in holders if changed_relations(r, relation)]
        records += given_from_the_other_side(holders, relation)
        if records:
            collected.append((model_cls, path[:-1], records))
    return collected


def _owners(session: Any, collected: Any) -> set[tuple[type[Any], tuple[Any, ...]]]:
    owners: set[tuple[type[Any], tuple[Any, ...]]] = set()
    with session.no_autoflush:
        for model_cls, path, records in collected:
            saved = [r for r in records if inspect(r).has_identity]
            if not path:  # the record is the owner
                keys = {tuple(inspect(r).identity) for r in saved if isinstance(r, model_cls)}
            else:
                keys = owner_keys(session, model_cls, path, saved) if saved else set()
            owners.update((model_cls, key) for key in keys)
    return owners


@event.listens_for(ModelSession, "before_flush")
def _before_flush(session: ModelSession, _context: object, _instances: object) -> None:
    session.info.pop(_PENDING, None)
    if (watched := _current()) is None:
        return
    if collected := _collect(session, watched[0]):
        # A record with its own changes is indexed by its own event.
        own = {
            (type(r), tuple(inspect(r).identity))
            for r in session.changes.found()
            if inspect(r).has_identity
        }
        session.info[_PENDING] = (collected, _owners(session, collected), own, watched[1])


@event.listens_for(ModelSession, "after_flush_postexec")
def _after_flush(session: ModelSession, _context: object) -> None:
    pending = session.info.pop(_PENDING, None)
    if pending is None:
        return
    collected, before, own, resync = pending
    changed: dict[type[Any], list[tuple[Any, ...]]] = {}
    for model_cls, identity in before | _owners(session, collected):
        if not any(issubclass(kind, model_cls) and key == identity for kind, key in own):
            changed.setdefault(model_cls, []).append(identity)
    for model_cls, identities in changed.items():
        await_only(resync(session, model_cls, identities))
