"""Async database validation rules: Unique and Exists (typed binding of form strings)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from karu._internal.scope import current_unit, get_attr_without_masking
from karu.i18n._translate import tr
from karu.validation._typed import db_bind_value
from karu.validation.rule import ValidationContext

__all__ = ["Exists", "Unique"]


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


def _resolve_target(
    target: str | type[Any], column: str | None, field_path: str
) -> tuple[str, str]:
    leaf = field_path.rsplit(".", 1)[-1]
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


class Unique:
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
        self._target = target
        self._column = column
        self._ignore = ignore
        self._ignore_column = ignore_column
        self._where = dict(where) if where else {}
        self._message = message

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        db = _resolve_db(ctx)
        table, col = _resolve_target(self._target, self._column, ctx.field_path)
        query = db.table(table).where(col, db_bind_value(ctx.model, ctx.field_path, value))
        for k, v in self._where.items():
            query = query.where(_validate_identifier(k), v)
        if self._ignore is not None:
            ig_col, ig_val = _ignore_pair(self._ignore, self._ignore_column, self._target)
            query = query.where(ig_col, "!=", ig_val)
        if await query.exists():
            return self._message or tr("The {field} has already been taken.", field=ctx.label)
        return None


class Exists:
    """Async DB rule asserting that at least one row matches the field value."""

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

    async def check(self, value: Any, ctx: ValidationContext) -> str | None:
        if value is None:
            return None
        db = _resolve_db(ctx)
        table, col = _resolve_target(self._target, self._column, ctx.field_path)
        query = db.table(table).where(col, db_bind_value(ctx.model, ctx.field_path, value))
        for k, v in self._where.items():
            query = query.where(_validate_identifier(k), v)
        if not await query.exists():
            return self._message or tr("The selected {field} is invalid.", field=ctx.label)
        return None
