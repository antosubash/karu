"""Async database validation rules: Unique and Exists (typed binding of form strings)."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from itertools import batched
from typing import Any
from uuid import UUID

from karu._internal.scope import current_unit, get_attr_without_masking
from karu.validation.rule import ValidationContext

__all__ = ["Exists", "Unique"]


_BATCH_SIZE = 500
_SCALARS = (str, bytes, bool, int, float, Decimal, UUID, date, datetime, time, timedelta)


def _validate_identifier(name: str) -> str:
    from karu.db.dialect import validate_identifier

    return validate_identifier(name)


def _current_app() -> Any:
    unit = current_unit()
    return unit.app if unit is not None else None


def _resolve_db(ctx: ValidationContext) -> Any:
    if ctx.db is not None:
        return ctx.db
    app = ctx.app if ctx.app is not None else _current_app()
    db = get_attr_without_masking(app, "db") if app is not None else None
    if db is None:
        raise RuntimeError("DB rule needs a DB: use `app.scope()` or ValidationContext(db=...).")
    return db


def _bind_value(value: Any, ctx: ValidationContext) -> Any:
    """Return what the handler will store, in its declared type, when SQL can compare it.

    Postgres refuses to compare a ``bigint`` or ``uuid`` column with a form's string.
    """
    final = ctx.final(value)
    return final if isinstance(final, _SCALARS) else value


def _resolve_target(
    target: str | type[Any], column: str | None, ctx: ValidationContext
) -> tuple[str, str]:
    leaf = ctx.field_name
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
    if spec is not None and ignore_column == "id":
        return str(spec.pk_column), ignore
    return _validate_identifier(ignore_column), ignore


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
        query = _resolve_db(ctx).table(table)
        for k, v in self._where.items():
            query = query.where(_validate_identifier(k), v)
        return query, col

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        raise NotImplementedError

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        query, col = self._query(ctx)
        return self._outcome(await query.where(col, _bind_value(value, ctx)).exists(), ctx)

    async def check_many(
        self, values: Sequence[Any], contexts: Sequence[ValidationContext]
    ) -> list[str | None]:
        """Check every item of a wildcard path with one query per batch, not one per item."""
        bound = [
            None if value is None else _bind_value(value, ctx)
            for value, ctx in zip(values, contexts, strict=True)
        ]
        distinct = {v for v in bound if v is not None and isinstance(v, Hashable)}
        query, col = self._query(contexts[0])
        rows: list[Any] = []
        for batch in batched(distinct, _BATCH_SIZE):
            rows += await query.where_in(col, batch).distinct().pluck(col)
        found = {str(row) for row in rows}
        # A row that equals no value as text means the database compares them differently
        # (letter case, number format), so ask it about each value that seems to be absent.
        exact = found <= {str(v) for v in distinct}
        return [
            None
            if value is None
            else self._outcome(True, ctx)
            if str(bind) in found
            else self._outcome(False, ctx)
            if exact
            else await self.check(value, ctx)
            for value, bind, ctx in zip(values, bound, contexts, strict=True)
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
        if self._ignore is not None:
            ig_col, ig_val = _ignore_pair(self._ignore, self._ignore_column, self._target)
            if isinstance(ig_val, str):  # often a route parameter, whatever the column's type
                query = query.where_raw(
                    f'CAST("{ig_col}" AS VARCHAR) <> :karu_ignored', {"karu_ignored": ig_val}
                )
            else:
                query = query.where(ig_col, "!=", ig_val)
        return query, col

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        if found:
            return self._message or f"The {ctx.field_path} has already been taken."
        return None


class Exists(_RowRule):
    """Async DB rule asserting that at least one row matches the field value."""

    def _outcome(self, found: bool, ctx: ValidationContext) -> str | None:
        if not found:
            return self._message or f"The selected {ctx.field_path} is invalid."
        return None
