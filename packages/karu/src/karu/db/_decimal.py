"""Exact decimals on SQLite, whose own numbers are whole or floating point.

A float gives back every decimal of up to 15 digits as it was written. So Karu stores a decimal as
a number, refuses one that would come back changed, and leaves arithmetic to the functions here,
which calculate in decimals.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from copy import copy
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite import dml
from sqlalchemy.dialects.sqlite.base import SQLiteCompiler
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import Grouping
from sqlalchemy.sql.functions import Function
from sqlalchemy.util import immutabledict

from karu.db.types import to_sqlite_number
from karu.numeric.decimal import parse

__all__ = [
    "DecimalConnection",
    "DecimalSQLiteCompiler",
    "fit",
    "fit_expressions",
    "from_number",
    "is_decimal",
    "to_number",
]

#: More digits than any number SQLite holds, and PostgreSQL's way of rounding.
_EXACT = Context(prec=1000, rounding=ROUND_HALF_UP)


def _round(value: Decimal, places: int) -> Decimal:
    return _EXACT.quantize(value, Decimal(1).scaleb(-places))


def fit(value: Any, precision: int, scale: int) -> Decimal:
    """Round ``value`` to a ``NUMERIC(precision, scale)`` as PostgreSQL does, or refuse it."""
    number = parse(value)
    if not number or number.adjusted() < precision:  # or it may be too large to write out
        rounded = _round(number, scale)
        if abs(rounded) < Decimal(10) ** (precision - scale):
            return rounded
    raise ValueError(f"{value!r} is too large for a decimal({precision}, {scale}) column.")


def to_number(value: Decimal) -> int | float:
    """Return the number that SQLite stores for a decimal, or refuse one it can't keep."""
    number = to_sqlite_number(value)
    if (number if isinstance(number, int) else Decimal(repr(number))) != value:
        raise ValueError(
            f"SQLite keeps 15 digits of a decimal, so {value} would change. Use PostgreSQL for "
            "longer ones."
        )
    return number


def from_number(value: float | str, scale: int) -> Decimal:
    """Return a stored number as a decimal with ``scale`` places, unless it has more of them."""
    number = parse(value)
    if number.adjusted() > 400:
        return number
    return exact if (exact := _round(number, scale)) == number else number


def _is_exact(value: Decimal) -> bool:
    """Return False for a float with traces of earlier arithmetic after its 15th digit."""
    return (
        len(value.normalize(_EXACT).as_tuple().digits) <= 15 or value == value.to_integral_value()
    )


def _calculate(work: Callable[..., Decimal], *, exact: bool) -> Callable[..., int | float | None]:
    def run(*values: Any) -> int | float | None:
        if any(value is None for value in values):
            return None
        numbers = [parse(value) for value in values]
        result = work(*numbers)
        return (
            to_number(result)
            if exact and all(map(_is_exact, numbers))
            else to_sqlite_number(result)
        )

    return run


def _rounded(value: Decimal, places: Decimal = Decimal(0)) -> Decimal:
    return _round(value, int(places))


class _Sum:
    def __init__(self) -> None:
        self.total, self.count, self.inexact = Decimal(0), 0, 0

    def step(self, value: Any) -> None:
        if value is not None:
            self._add(parse(value), 1)

    def inverse(self, value: Any) -> None:
        if value is not None:
            self._add(parse(value).copy_negate(), -1)

    def _add(self, number: Decimal, count: int) -> None:
        self.total, self.count = _EXACT.add(self.total, number), self.count + count
        self.inexact += 0 if _is_exact(number) else count

    def value(self) -> int | float | None:
        if not self.count:
            return None
        return to_sqlite_number(self.total) if self.inexact else to_number(self.total)

    def finalize(self) -> int | float | None:
        return self.value()


class _Average(_Sum):
    def value(self) -> int | float | None:
        return to_sqlite_number(self.total / self.count) if self.count else None


#: The number of arguments, the work, and whether to refuse a result with too many digits. Products
#: and quotients have more digits than anyone needs, and are rounded when they are stored.
_FUNCTIONS: dict[str, tuple[int, Callable[..., Decimal], bool]] = {
    "decimal_add": (2, _EXACT.add, True),
    "decimal_sub": (2, _EXACT.subtract, True),
    "decimal_mul": (2, _EXACT.multiply, False),
    "decimal_div": (2, _EXACT.divide, False),
    "decimal_mod": (2, _EXACT.remainder, False),
    "decimal_round": (-1, _rounded, False),
}


class DecimalConnection(sqlite3.Connection):
    """A connection with exact arithmetic for decimals: ``decimal_add(price, 0.2)``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for name, (count, work, exact) in _FUNCTIONS.items():
            self.create_function(name, count, _calculate(work, exact=exact), deterministic=True)
        for name, total in (("decimal_sum", _Sum), ("decimal_avg", _Average)):
            self.create_window_function(name, 1, total)


_OPERATORS = {
    operators.add: "decimal_add",
    operators.sub: "decimal_sub",
    operators.mul: "decimal_mul",
    operators.truediv: "decimal_div",
    operators.mod: "decimal_mod",
}


#: Functions that return the type of their first argument, which SQLAlchemy doesn't know.
_SAME_TYPE = frozenset({"abs", "avg", "nullif", "round"})


def is_decimal(element: Any) -> bool:
    """Return True for an expression whose type is a decimal, not a float."""
    if isinstance(element, sa.Label | Grouping | sa.Over):
        return is_decimal(element.element)
    if isinstance(element, sa.BinaryExpression) and element.operator in _OPERATORS:
        return is_decimal(element.left) or is_decimal(element.right)
    if isinstance(element, Function) and element.name.lower() in _SAME_TYPE:
        return any(is_decimal(value) for value in [*element.clauses][:1])
    kind = getattr(element, "type", None)
    return kind is not None and kind._type_affinity is sa.Numeric


class _Unrounded(sa.types.UserDefinedType[Decimal]):
    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        return lambda value: None if value is None else parse(value)


class DecimalSQLiteCompiler(SQLiteCompiler):
    """Write arithmetic on decimal columns with the functions of ``DecimalConnection``."""

    def visit_binary(
        self,
        binary: Any,
        override_operator: Any = None,
        eager_grouping: bool = False,
        from_linter: Any = None,
        lateral_from_linter: Any = None,
        **kw: Any,
    ) -> str:
        name = _OPERATORS.get(override_operator or binary.operator)
        if name is None or not (is_decimal(binary.left) or is_decimal(binary.right)):
            return super().visit_binary(
                binary, override_operator, eager_grouping, from_linter, lateral_from_linter, **kw
            )
        return f"{name}({self.process(binary.left, **kw)}, {self.process(binary.right, **kw)})"

    def _add_to_result_map(self, keyname: Any, name: Any, objects: Any, type_: Any) -> None:
        if type_._type_affinity is not sa.Numeric and any(
            is_decimal(element) for element in objects
        ):
            type_ = _Unrounded()
        super()._add_to_result_map(keyname, name, objects, type_)

    def _decimal_function(self, name: str, func: Any, **kw: Any) -> str:
        given = [*func.clauses]
        prefix = "decimal_" if given and is_decimal(given[0]) else ""
        return f"{prefix}{name}{self.function_argspec(func, **kw)}"

    def visit_sum_func(self, func: Any, **kw: Any) -> str:
        return self._decimal_function("sum", func, **kw)

    def visit_avg_func(self, func: Any, **kw: Any) -> str:
        return self._decimal_function("avg", func, **kw)

    def visit_round_func(self, func: Any, **kw: Any) -> str:
        return self._decimal_function("round", func, **kw)


def fit_expressions(statement: Any) -> Any:
    """Round what an UPDATE or INSERT calculates for a decimal column, as PostgreSQL does."""
    if not isinstance(statement, sa.Update | sa.Insert):
        return statement
    model = statement._propagate_attrs.get("plugin_subject")
    columns = statement.table.c if model is None else model.mapper.columns
    clause = statement._post_values_clause

    def fitted(values: Any) -> tuple[dict[Any, Any], bool]:
        changed_any = False
        out: dict[Any, Any] = {}
        for key, value in dict(values).items():
            new_val = _fit_expression(columns, key, value)
            if new_val is not value:
                changed_any = True
            out[key] = new_val
        return out, changed_any

    new_values = None
    values_changed = False
    if statement._values:
        new_values, values_changed = fitted(statement._values)

    new_multi = None
    multi_changed = False
    if statement._multi_values:
        rows_out = []
        for rows in statement._multi_values:
            row_list = []
            for row in rows:
                if isinstance(row, dict):
                    frow, fchanged = fitted(row)
                    if fchanged:
                        multi_changed = True
                    row_list.append(frow)
                else:
                    row_list.append(row)
            rows_out.append(row_list)
        new_multi = tuple(rows_out)

    new_clause_values = None
    clause_changed = False
    if isinstance(clause, dml.OnConflictDoUpdate):
        new_clause_values, clause_changed = fitted(clause.update_values_to_set)

    if not (values_changed or multi_changed or clause_changed):
        return statement

    changed = statement._generate()
    if new_values is not None:
        changed._values = immutabledict(new_values)
    if new_multi is not None:
        changed._multi_values = new_multi
    if isinstance(clause, dml.OnConflictDoUpdate) and new_clause_values is not None:
        changed._post_values_clause = copy(clause)
        changed._post_values_clause.update_values_to_set = new_clause_values
    return changed


def _fit_expression(columns: Any, key: Any, value: Any) -> Any:
    if not isinstance(value, sa.ClauseElement):
        return value
    column = columns.get(key) if isinstance(key, str) else key
    scale = getattr(getattr(column, "type", None), "scale", None)
    if scale is None or not is_decimal(column):
        return value
    if isinstance(value, sa.BindParameter):
        return sa.type_coerce(value, column.type)  # which rounds it, or refuses it
    return sa.func.decimal_round(value, scale)
