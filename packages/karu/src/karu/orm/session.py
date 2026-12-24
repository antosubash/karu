"""The session behaviour of Karu's models: soft deletes and clear errors for missing data."""

from __future__ import annotations

from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from typing import Any, cast

from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    ORMExecuteState,
    Session,
    object_session,
    with_loader_criteria,
)
from sqlalchemy.sql import visitors
from sqlalchemy.util.concurrency import in_greenlet

from karu.dates import now
from karu.orm.model import SoftDeletes

__all__ = ["ModelSession", "force_delete"]


_NOT_TRASHED = with_loader_criteria(
    SoftDeletes, lambda model: model.deleted_at.is_(None), include_aliases=True
)


class ModelSession(Session):
    """A session that keeps the rows of ``SoftDeletes`` models when they are deleted."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.deleted_for_good: set[object] = set()
        self.merging = False

    def delete(self, instance: object) -> None:
        state = inspect(instance, raiseerr=False)
        if not isinstance(instance, SoftDeletes) or state is None or not state.has_identity:
            super().delete(instance)
            return
        if instance not in self:
            self.add(instance)
        if instance.deleted_at is None:
            instance.deleted_at = now()

    def delete_all(self, instances: Iterable[object]) -> None:
        for instance in instances:
            self.delete(instance)

    def force_delete(self, instance: object) -> None:
        """Delete a row for good, and the rows that a relation's cascade deletes with it."""
        before = set(self.deleted)
        super().delete(instance)
        self.deleted_for_good.update(set(self.deleted) - before, [instance])

    def merge[T](self, instance: T, **kwargs: Any) -> T:
        with self._merging():
            return super().merge(instance, **kwargs)

    def merge_all[T](self, instances: Iterable[T], **kwargs: Any) -> Sequence[T]:
        with self._merging():
            return super().merge_all(instances, **kwargs)

    @contextmanager
    def _merging(self) -> Generator[None]:
        self.merging = True
        try:
            yield
        finally:
            self.merging = False


async def force_delete(session: AsyncSession, instance: object) -> None:
    """Delete a row for good, also of a ``SoftDeletes`` model.

    So are the rows that a relation's ``cascade="all, delete"`` deletes with it.
    """
    await session.run_sync(lambda sync: cast(ModelSession, sync).force_delete(instance))


@event.listens_for(SoftDeletes, "before_delete", propagate=True)
def _refuse_lost_rows(_mapper: object, _connection: object, instance: object) -> None:
    """Stop a relation's cascade, which deletes rows without calling ``session.delete()``."""
    session = object_session(instance)
    if isinstance(session, ModelSession) and instance not in session.deleted_for_good:
        name = type(instance).__name__
        raise TypeError(
            f"A relation's cascade would delete a {name} for good. Delete it with "
            "session.delete(), or use orm.force_delete() to remove the rows."
        )


@event.listens_for(ModelSession, "do_orm_execute")
def _on_execute(state: ORMExecuteState) -> None:
    if not in_greenlet():  # not from an awaited call, but from reading an attribute
        _refuse_hidden_query(state)
    options = state.execution_options
    session = cast(ModelSession, state.session)
    if state.is_column_load or options.get("with_trashed"):
        return
    if session.merging and not state.is_relationship_load:
        return  # it looks up a row by its key, which a deleted row still holds
    mapper = state.bind_mapper
    if mapper is not None and issubclass(mapper.class_, SoftDeletes):
        if state.is_delete:
            if options.get("force_delete"):
                return
            raise TypeError(
                f"delete({mapper.class_.__name__}) would delete rows for good. Use update() to set "
                "deleted_at, or add .execution_options(force_delete=True)."
            )
        if state.is_update and state.is_executemany:
            raise TypeError(
                f"update({mapper.class_.__name__}) with a list of rows also changes deleted ones. "
                "Add .execution_options(with_trashed=True) if that is right."
            )
    if not state.is_insert:
        state.statement = state.statement.options(_NOT_TRASHED)
    elif (source := cast(Any, state.statement).select) is not None:
        mappers = () if mapper is None else mapper.registry.mappers
        tables = {m.local_table for m in mappers if issubclass(m.class_, SoftDeletes)}
        if any(part in tables for part in visitors.iterate(source)):
            raise TypeError(
                "insert().from_select() also copies deleted rows. Filter them out with "
                "where(...deleted_at.is_(None)), and add .execution_options(with_trashed=True)."
            )


def _refuse_hidden_query(state: ORMExecuteState) -> None:
    """Explain why reading an attribute failed. It needs a query, and can't wait for one."""
    owner = state.lazy_loaded_from
    if owner is None:
        name = "this model" if state.bind_mapper is None else state.bind_mapper.class_.__name__
        raise RuntimeError(
            f"A column of {name} isn't loaded. Load it with `await session.refresh(...)`."
        )
    model = owner.mapper.class_.__name__
    path: Any = state.loader_strategy_path
    relation = path[-1].key
    raise RuntimeError(
        f"{model}.{relation} isn't loaded. Ask for it in the query with "
        f"`.options(selectinload({model}.{relation}))`, or load it with "
        f'`await session.refresh(instance, ["{relation}"])`.'
    )
