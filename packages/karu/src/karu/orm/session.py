"""The session behaviour of Karu's models: soft deletes and clear errors for missing data."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import (
    Mapper,
    ORMExecuteState,
    Session,
    object_session,
    with_loader_criteria,
)
from sqlalchemy.util.concurrency import in_greenlet

from karu.dates import now
from karu.orm._audit_capture import AuditCapture
from karu.orm._lifecycle import Changes
from karu.orm.model import Model, SoftDeletes
from karu.orm.tenants import (
    belongs_elsewhere,
    claim_new_rows,
    limit_to_tenant,
    refuse_bulk,
    refuse_other_tenant,
)

__all__ = ["ModelSession", "force_delete"]


_NOT_TRASHED = with_loader_criteria(
    SoftDeletes, lambda model: model.deleted_at.is_(None), include_aliases=True
)


class ModelSession(Session):
    """A session that keeps the rows of ``SoftDeletes`` models when they are deleted."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.changes = Changes()
        self.audit_capture = AuditCapture()
        self.removing: object | None = None
        self.removing_rows = False

    def _identity_lookup(self, *args: Any, **kwargs: Any) -> Any:
        """Look for an object that the session has already, for get() and for relations."""
        found = super()._identity_lookup(*args, **kwargs)
        return None if belongs_elsewhere(found) else found

    def refresh(self, instance: object, *args: Any, **kwargs: Any) -> None:
        refuse_other_tenant(instance)
        super().refresh(instance, *args, **kwargs)

    def _bulk_save_mappings(self, mapper: Any, *args: Any, **kwargs: Any) -> None:
        """Do the work of the ``bulk_*`` methods, which call no listener."""
        refuse_bulk(inspect(mapper).mapper.class_)
        super()._bulk_save_mappings(mapper, *args, **kwargs)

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
        self.removing = instance
        try:
            self.flush()  # so that other pending changes aren't let through too
            if inspect(
                instance, raiseerr=True
            ).deleted:  # it was removed from a "delete-orphan" relation
                return
            super().delete(instance)
            self.removing_rows = True
            self.flush()
        finally:
            self.removing = None
            self.removing_rows = False


async def force_delete(session: AsyncSession, instance: object) -> None:
    """Delete a row for good, also of a ``SoftDeletes`` model. This sends all changes so far.

    So are the rows that a relation's ``cascade="all, delete"`` deletes with it.
    """
    await session.run_sync(lambda sync: cast(ModelSession, sync).force_delete(instance))


@event.listens_for(ModelSession, "before_flush")
def _before_flush(session: ModelSession, _context: object, _instances: object) -> None:
    claim_new_rows(session)
    session.changes.before_flush(session)
    session.audit_capture.before_flush(session)


@event.listens_for(ModelSession, "after_flush_postexec")
def _after_flush(session: ModelSession, _context: object) -> None:
    session.audit_capture.after_flush()
    session.changes.after_flush()


@event.listens_for(ModelSession, "after_soft_rollback")
def _after_soft_rollback(session: ModelSession, _previous_transaction: object) -> None:
    session.audit_capture.clear()


@event.listens_for(Model, "before_delete", propagate=True)
def _before_delete(_mapper: object, _connection: object, instance: Model) -> None:
    """See a relation's cascade, which deletes rows without calling ``session.delete()``."""
    session = object_session(instance)
    if not isinstance(session, ModelSession):
        return
    allowed = session.removing_rows or session.removing is instance
    if isinstance(instance, SoftDeletes) and not allowed:
        name = type(instance).__name__
        raise TypeError(
            f"A relation's cascade would delete a {name} for good. Delete it with "
            "session.delete(), or remove its row with orm.force_delete()."
        )
    session.changes.before_delete(instance)
    session.audit_capture.before_delete(instance)


@event.listens_for(ModelSession, "do_orm_execute")
def _on_execute(state: ORMExecuteState) -> None:
    if not in_greenlet():  # not from an awaited call, but from reading an attribute
        _refuse_hidden_query(state)
    limit_to_tenant(state)
    if state.is_column_load:
        return
    options = state.execution_options
    mapper = state.bind_mapper
    of_kept_rows = mapper is not None and issubclass(mapper.class_, SoftDeletes)
    if state.is_delete and of_kept_rows:
        if options.get("force_delete"):
            return
        raise TypeError(
            f"delete({_name(mapper)}) would delete rows for good. Use update() to set "
            "deleted_at, or add .execution_options(force_delete=True)."
        )
    if options.get("with_trashed"):
        return
    # SQLAlchemy ignores the filter in the next two cases.
    if state.is_update and state.is_executemany and of_kept_rows:
        raise TypeError(
            f"update({_name(mapper)}) with a list of rows also changes deleted ones. "
            "Add .execution_options(with_trashed=True) if that is right."
        )
    if state.is_insert:
        if cast(Any, state.statement).select is not None:
            raise TypeError(
                "insert().from_select() also reads deleted rows. Filter them out yourself, and add "
                ".execution_options(with_trashed=True)."
            )
        return
    state.statement = state.statement.options(_NOT_TRASHED)


def _name(mapper: Mapper[Any] | None) -> str:
    return "this model" if mapper is None else mapper.class_.__name__


def _refuse_hidden_query(state: ORMExecuteState) -> None:
    """Explain why reading an attribute failed. It needs a query, and can't wait for one."""
    owner = state.lazy_loaded_from
    if owner is None:
        raise RuntimeError(
            f"A column of {_name(state.bind_mapper)} isn't loaded. "
            "Load it with `await session.refresh(...)`."
        )
    model = owner.mapper.class_.__name__
    path: Any = state.loader_strategy_path
    relation = path[-1].key
    raise RuntimeError(
        f"{model}.{relation} isn't loaded. Ask for it in the query with "
        f"`.options(selectinload({model}.{relation}))`, or load it with "
        f'`await session.refresh(instance, ["{relation}"])`.'
    )
