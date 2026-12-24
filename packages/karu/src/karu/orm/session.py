"""The session behaviour of Karu's models: soft deletes and clear errors for missing data."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria
from sqlalchemy.util.concurrency import in_greenlet

from karu.dates import now
from karu.orm.model import SoftDeletes

__all__ = ["ModelSession", "force_delete"]


class ModelSession(Session):
    """A session that keeps the rows of ``SoftDeletes`` models when they are deleted."""

    def delete(self, instance: object) -> None:
        state = inspect(instance, raiseerr=False)
        if not isinstance(instance, SoftDeletes) or state is None or not state.has_identity:
            super().delete(instance)
            return
        if state.detached:  # loaded by another session
            self.add(instance)
        if instance.deleted_at is None:
            instance.deleted_at = now()

    def delete_all(self, instances: Iterable[object]) -> None:
        for instance in instances:
            self.delete(instance)


async def force_delete(session: AsyncSession, instance: SoftDeletes) -> None:
    """Delete the row of a ``SoftDeletes`` model for good."""
    await session.run_sync(lambda sync: Session.delete(sync, instance))


@event.listens_for(ModelSession, "do_orm_execute")
def _on_execute(state: ORMExecuteState) -> None:
    if not in_greenlet():  # not from an awaited call, but from reading an attribute
        _refuse_hidden_query(state)
    if state.is_column_load:
        return
    options = state.execution_options
    if state.is_delete and not options.get("force_delete"):
        mapper = state.bind_mapper
        if mapper is not None and issubclass(mapper.class_, SoftDeletes):
            raise TypeError(
                f"delete({mapper.class_.__name__}) would delete rows for good. Use update() to set "
                "deleted_at, or add .execution_options(force_delete=True)."
            )
        return
    if (state.is_select or state.is_update) and not options.get("with_trashed"):
        state.statement = state.statement.options(
            with_loader_criteria(
                SoftDeletes, lambda model: model.deleted_at.is_(None), include_aliases=True
            )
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
