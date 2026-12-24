"""Async database validation rules: Unique and Exists (typed binding of form strings)."""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Hashable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import UUID

from karu._internal.scope import current_app, get_attr_without_masking
from karu.i18n._translate import tr
from karu.validation.rule import ValidationContext

if TYPE_CHECKING:
    from karu.validation._rules_models import ModelRows

__all__ = ["Exists", "Unique"]


_SCALARS = (str, bool, int, float, Decimal, UUID, date, datetime, time, timedelta)


def _validate_identifier(name: str) -> str:
    from karu.db.dialect import validate_identifier

    return validate_identifier(name)


def _resolve_db(ctx: ValidationContext) -> Any:
    if ctx.db is not None:
        return ctx.db
    db = get_attr_without_masking(ctx.app or current_app(), "db")
    if db is None:
        raise RuntimeError("DB rule needs a DB: use `app.scope()` or ValidationContext(db=...).")
    return db


def _bind_value(value: Any, ctx: ValidationContext, target: str | type[Any]) -> Any:
    """Return what the handler will store, or the submitted value if SQL can't compare that.

    Postgres refuses to compare a ``bigint`` or ``uuid`` column with a form's string.
    """
    final = ctx.final(value)
    if _is_mapped(target):  # SQLAlchemy knows how each column stores a value
        return final if final is None or isinstance(final, (*_SCALARS, Enum)) else value
    dialect = _resolve_db(ctx).dialect.name
    if dialect == "postgresql" and isinstance(final, (UUID, date, time)):
        return str(final)  # a string fits a text column too
    if dialect == "sqlite" and isinstance(final, timedelta):
        return value  # SQLite has no form for one
    return final if final is None or isinstance(final, _SCALARS) else value


def _is_mapped(target: Any) -> bool:
    return getattr(target, "__mapper__", None) is not None


def _resolve_target(
    target: str | type[Any], column: str | None, ctx: ValidationContext
) -> tuple[Any, str]:
    leaf = ctx.field_names[-1]
    if _is_mapped(target):
        return target, column or leaf
    if isinstance(target, str):
        return _validate_identifier(target), _validate_identifier(column or leaf)
    spec = getattr(target, "__karu_model_spec__", None)
    if spec is None:
        raise TypeError(f"Expected table name or Karu model class, got {target!r}.")
    raw_col = column or leaf
    mapped_col = spec.field_to_column.get(raw_col, raw_col)
    return _validate_identifier(str(spec.table)), _validate_identifier(str(mapped_col))


def _ignore_pair(ignore: Any, ignore_column: str, target: str | type[Any]) -> tuple[str, Any]:
    spec = getattr(target, "__karu_model_spec__", None)
    if hasattr(ignore, "__karu_model_spec__"):
        ig_spec = ignore.__karu_model_spec__
        return str(ig_spec.pk_column), getattr(ignore, ig_spec.pk_field)
    if _is_mapped(type(ignore)):
        from karu.validation._rules_models import ignored_key

        return ignored_key(ignore)
    if spec is not None and ignore_column == "id":
        return str(spec.pk_column), ignore
    return _validate_identifier(ignore_column), ignore


async def _lookup[T](db: Any, query: Any, answer: Awaitable[T]) -> T | None:
    """Return the answer, or None if a value can't be compared with the column.

    ``query`` has the rule's own conditions only, and an error in those is raised.
    """
    from karu.db.errors import DBError, is_unusable_value
    from karu.validation._rules_models import refused_by_type

    # PostgreSQL gives up on a whole transaction after an error, unless there is a savepoint.
    in_postgres_tx = db.dialect.name == "postgresql" and db.in_transaction()
    savepoint = db.transaction() if in_postgres_tx else contextlib.nullcontext()
    try:
        async with savepoint:
            return await answer
    except (DBError, OverflowError) as exc:
        if not is_unusable_value(exc) and not refused_by_type(exc):
            raise
    await query.exists()
    return None


class _RowRule:
    """Shared lookup for rules that ask whether a row holds the field's value."""

    def __init__(
        self,
        target: str | type[Any],
        column: str | None = None,
        *,
        where: Mapping[str, Any] | None = None,
        message: str | None = None,
    ) -> None:
        self._target = target
        self._column = column
        self._where = dict(where) if where else {}
        self._message = message

    def _query(self, ctx: ValidationContext) -> tuple[Any, str]:
        """Return the query for candidate rows, and the column to compare."""
        table, col = _resolve_target(self._target, self._column, ctx)
        if _is_mapped(table):
            rows = self._model_rows(_resolve_db(ctx), table, col)
            for name, value in self._where.items():
                rows = rows.where(name, value)
            return rows, col
        query = _resolve_db(ctx).table(table)
        for k, v in self._where.items():
            query = query.where(_resolve_target(self._target, k, ctx)[1], v)
        return query, col

    def _model_rows(self, db: Any, model: type[Any], column: str) -> ModelRows:
        from karu.validation._rules_models import ModelRows

        del column
        return ModelRows(db, model)

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        raise NotImplementedError

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if ctx.final(value) is None:  # which also needs no database
            return None
        bound = _bind_value(value, ctx, self._target)
        query, col = self._query(ctx)
        db = _resolve_db(ctx)
        found = await _lookup(db, query, query.where(col, bound).exists())
        return self._outcome(bool(found), ctx)

    async def check_many(
        self, values: Sequence[Any], contexts: Sequence[ValidationContext]
    ) -> list[str | None]:
        """Check every item of a wildcard path in batches, not with one query per item."""
        pairs = list(zip(values, contexts, strict=True))
        if all(ctx.final(value) is None for value, ctx in pairs):
            return [None] * len(pairs)
        bound = [_bind_value(value, ctx, self._target) for value, ctx in pairs]
        overridden = type(self).check is not _RowRule.check  # so a subclass decides item by item
        # In a mapping, each key names its own column.
        columns = {_resolve_target(self._target, self._column, ctx) for ctx in contexts}
        if overridden or len(columns) > 1 or not all(isinstance(bind, Hashable) for bind in bound):
            return [await self.check(value, ctx) for value, ctx in pairs]
        query, col = self._query(contexts[0])
        wanted = list(dict.fromkeys(bind for bind in bound if bind is not None))
        answers = await _lookup(_resolve_db(contexts[0]), query, query.exists_each(col, wanted))
        if answers is None:  # so ask for each value, to find out which it is
            return [await self.check(value, ctx) for value, ctx in pairs]
        found = dict(zip(wanted, answers, strict=True))
        return [
            None if bind is None else self._outcome(found[bind], ctx)
            for bind, ctx in zip(bound, contexts, strict=True)
        ]


class Unique(_RowRule):
    """Async DB rule asserting that no row matches the field value (with optional ignore/where)."""

    def __init__(
        self,
        target: str | type[Any],
        column: str | None = None,
        *,
        ignore: Any = None,
        ignore_column: str = "id",
        where: Mapping[str, Any] | None = None,
        message: str | None = None,
    ) -> None:
        super().__init__(target, column, where=where, message=message)
        self._ignore = ignore
        self._ignore_column = ignore_column

    def _query(self, ctx: ValidationContext) -> tuple[Any, str]:
        query, col = super()._query(ctx)
        if self._ignore is not None and _is_mapped(self._target):
            query = query.except_row(self._ignore, self._ignore_column)
        elif self._ignore is not None:
            import sqlalchemy as sa

            ig_col, ig_val = _ignore_pair(self._ignore, self._ignore_column, self._target)
            if isinstance(ig_val, str):  # often a route parameter, whatever the column's type
                forms = [ig_val]
                with contextlib.suppress(ValueError):
                    forms.append(str(UUID(ig_val)))

                def _is_other_row(column: Any, dialect: Any) -> Any:
                    # SQLite compares text by the column's type, and PostgreSQL refuses to.
                    is_sqlite = dialect.name == "sqlite"
                    key = column(ig_col) if is_sqlite else sa.cast(column(ig_col), sa.String)
                    return key.not_in(forms)

                query = query.where_expr(_is_other_row)
            else:
                query = query.where(ig_col, "!=", ig_val)
        return query, col

    def _model_rows(self, db: Any, model: type[Any], column: str) -> ModelRows:
        from karu.validation._rules_models import ModelRows

        names = [column, *self._where]
        if self._ignore_column != "id":
            names.append(self._ignore_column)
        return ModelRows.of_table(db, model, names)

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        if found:
            return self._message or tr("The {field} has already been taken.", field=ctx.label)
        return None


class Exists(_RowRule):
    """Async DB rule asserting that at least one row matches the field value."""

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        if not found:
            return self._message or tr("The selected {field} is invalid.", field=ctx.label)
        return None
