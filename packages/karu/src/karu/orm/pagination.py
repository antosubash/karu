"""Pages of a ``select()``, and the model that a route names."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from typing import Any, cast

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy.exc import InvalidRequestError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Mapper
from sqlalchemy.types import TypeEngine

from karu._internal.errors import model_not_found
from karu.db.errors import DBError, is_unusable_value
from karu.orm._output import hidden_names
from karu.orm.types import EnumValue, stored
from karu.pagination.cursor import (
    Cursor,
    CursorPaginator,
    InvalidCursorError,
    check_per_page,
    cursor_direction,
    cursor_page,
    is_type_mismatch,
    keyset_condition,
    read_cursor,
)
from karu.pagination.paginator import Paginator, SimplePaginator, check_page_args
from karu.strings import snake

__all__ = ["cursor_paginate", "from_key", "from_route", "paginate", "simple_paginate"]


def _selects_only_entities(query: sa.Select[Any]) -> bool:
    descs = query.column_descriptions
    return bool(descs) and all(
        desc["entity"] is not None and desc["expr"] is desc["entity"] for desc in descs
    )


def _count_query(query: sa.Select[Any]) -> sa.Select[Any]:
    """Build a direct ``SELECT count(*)`` for simple queries, falling back to a subquery."""
    if (
        not query._distinct
        and not query._distinct_on
        and not query._group_by_clauses
        and not query._having_criteria
        and query._limit_clause is None
        and query._offset_clause is None
        and query._fetch_clause is None
        and query._for_update_arg is None
        and not query._prefixes
        and not query._suffixes
        and not query._setup_joins
        and _selects_only_entities(query)
    ):
        return query.with_only_columns(sa.func.count(), maintain_column_froms=True).order_by(None)
    return sa.select(sa.func.count()).select_from(query.order_by(None).subquery())


async def paginate[T](
    session: AsyncSession, query: sa.Select[T], *, page: int = 1, per_page: int = 15
) -> Paginator[T]:
    """Return one page of ``query`` and the number of all its rows."""
    check_page_args(page, per_page)
    counted = _count_query(query)
    options = query.get_execution_options()
    total = await session.scalar(counted, execution_options=options)
    items = await _offset_page(session, query, page, per_page, per_page)
    return Paginator(items=items, total=total or 0, per_page=per_page, current_page=page)


async def simple_paginate[T](
    session: AsyncSession, query: sa.Select[T], *, page: int = 1, per_page: int = 15
) -> SimplePaginator[T]:
    """Return one page of ``query``, and whether more rows follow, without counting them."""
    check_page_args(page, per_page)
    items = await _offset_page(session, query, page, per_page, per_page + 1)
    return SimplePaginator(
        items=items[:per_page],
        per_page=per_page,
        current_page=page,
        has_more=len(items) > per_page,
    )


async def cursor_paginate[T](
    session: AsyncSession,
    query: sa.Select[T],
    *,
    order_by: InstrumentedAttribute[Any] | None = None,
    direction: str = "asc",
    cursor: str | Cursor | None = None,
    per_page: int = 15,
) -> CursorPaginator[T]:
    """Return the rows after or before ``cursor``, without skipping any when rows are added.

    They are sorted by ``order_by``, and by the primary key where its values are equal.
    """
    check_per_page(per_page)
    columns: list[Any] = _sort_columns(query, order_by)
    parsed = read_cursor(cursor, len(columns))
    if parsed is not None and None in parsed.values[-len(_primary_key(query)) :]:
        raise InvalidCursorError("The cursor doesn't name a row.")
    sort_dir = cursor_direction(direction, parsed)
    dialect = session.get_bind().dialect.name
    if dialect == "sqlite":
        # Compare what is stored. The same moment can be written in more than one way there.
        columns = [sa.type_coerce(column, sa.types.NULLTYPE) for column in columns]
    labelled = [column.label(f"_cursor_{index}") for index, column in enumerate(columns)]
    rows_query: Any = query.order_by(None).add_columns(*labelled)
    rows_query = rows_query.order_by(*(getattr(column, sort_dir)() for column in columns))
    if parsed is not None:
        keys = [
            (column, None if value is None else sa.literal(_checked(column, value), column.type))
            for column, value in zip(columns, parsed.values, strict=True)
        ]
        rows_query = rows_query.where(
            keyset_condition(keys, sort_dir, dialect, last_is_unique=True)
        )
    try:
        rows = await _fetch(session, rows_query.limit(per_page + 1))
    except (DBError, SQLAlchemyError, OverflowError) as exc:
        if parsed is not None and (is_type_mismatch(exc) or _refused_by_type(exc)):
            raise InvalidCursorError("The cursor doesn't fit this list's sort column.") from exc
        raise
    page = cursor_page(
        rows, per_page, parsed, lambda row: _cursor_values(columns, row[-len(columns) :])
    )
    return page.map(lambda row: row[0])


async def from_route[M](
    session: AsyncSession, model: type[M] | sa.Select[M], request: Any, param: str | None = None
) -> M:
    """Return the model whose key is in a route parameter, or answer with a 404.

    The parameter is ``param``, or the model's name, such as ``{blog_post}`` for ``BlogPost``.
    The rest is as in ``from_key()``.
    """
    if isinstance(model, sa.Select):
        name = param or snake(_entity(model)[1].class_.__name__)
        return await from_key(session, model, request.path_value(name))
    name = param or _snake_name(model.__name__)
    return await from_key(session, model, request.path_value(name))


async def from_key[M](
    session: AsyncSession,
    model: type[M] | sa.Select[M],
    key: str | None,
    *,
    by: InstrumentedAttribute[Any] | None = None,
) -> M:
    """Return the model with a key that a visitor sent as text, or answer with a 404.

    A key that is None, because the visitor sent none, is a 404 too.

    The key is ``by``, or else the attribute that ``__route_key__`` names, or the primary key.
    Pass a ``select()`` to load relations or to narrow down what can be found.
    """
    by_given = by is not None
    is_select = isinstance(model, sa.Select)
    if is_select:
        query = model
        entity, mapper = _entity(query)
        kind: type[Any] = mapper.class_
    else:
        kind = model
        entity = model
        mapper = cast("Mapper[Any]", sa.inspect(model).mapper)
        query = None

    if key is None:
        raise model_not_found(kind)

    is_single_pk = False
    if by is None:
        by, is_single_pk = _resolve_route_key(entity, kind, mapper)

    try:
        value = _key_value(by.type, key, session.get_bind().dialect)
    except (ValueError, LookupError, OverflowError) as exc:
        raise model_not_found(kind) from exc

    # Fast path: plain model class lookup by single primary key on a fresh identity map.
    if not is_select and is_single_pk and not session.identity_map:
        try:
            found = await session.get(kind, value)
        except (DBError, SQLAlchemyError, OverflowError) as exc:
            if is_unusable_value(exc):
                raise model_not_found(kind) from exc
            raise
        if found is None:
            raise model_not_found(kind)
        return found

    if query is None:
        query = sa.select(kind)
    narrowed = query.where(by == value)
    if by_given and len(narrowed.get_final_froms()) > len(query.get_final_froms()):
        raise ValueError(f"The query doesn't select from the model or alias that {by} belongs to.")
    try:
        # unique() because a list that is loaded with a join repeats its row.
        found = (await session.scalars(narrowed)).unique().first()
    except (DBError, SQLAlchemyError, OverflowError) as exc:
        if is_unusable_value(exc):
            raise model_not_found(kind) from exc
        raise
    if found is None:
        raise model_not_found(kind)
    return found


@lru_cache(maxsize=256)
def _snake_name(name: str) -> str:
    return snake(name)


@lru_cache(maxsize=64)
def _type_adapter(tp: type[Any]) -> TypeAdapter[Any]:
    return TypeAdapter(tp)


def _resolve_route_key(
    entity: Any, kind: type[Any], mapper: Mapper[Any]
) -> tuple[InstrumentedAttribute[Any], bool]:
    pk = mapper.primary_key
    if name := getattr(kind, "__route_key__", None):
        is_pk = len(pk) == 1 and mapper.get_property_by_column(pk[0]).key == name
        return getattr(entity, name), is_pk
    if len(pk) != 1:
        raise ValueError(
            f"{kind.__name__} has a primary key of several columns. "
            "Name one that is unique, with by= or __route_key__."
        )
    return getattr(entity, mapper.get_property_by_column(pk[0]).key), True


def _key_value(kind: TypeEngine[Any], key: str, dialect: sa.Dialect) -> Any:
    """Return the value that ``key`` writes, or raise an error if the column can't have it.

    This is found out before the query, because PostgreSQL ends the transaction of a query with a
    value that it refuses, and because an error then could also come from the caller's own query.
    """
    if isinstance(kind, sa.Enum) and not kind.enum_class:
        value = kind.enums[kind.enums.index(key)]
    elif issubclass(kind.python_type, Enum):
        value = next((member for member in kind.python_type if str(member.value) == key), None)
        if value is None:
            value = _converted(kind.python_type, key)  # an enum can accept more than its values
    else:
        key.encode()  # refuses text that isn't Unicode
        value = _type_adapter(kind.python_type).validate_python(key)
    fitting = kind.dialect_impl(dialect)
    to_send = fitting.bind_processor(dialect)
    sent = _converted(to_send, value) if to_send else value
    if dialect.name == "postgresql":
        _check_range(fitting, sent)
    return value


def _converted(convert: Callable[[Any], Any], value: Any) -> Any:
    try:
        return convert(value)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def _check_range(kind: TypeEngine[Any], value: Any) -> None:
    if isinstance(kind, sa.TypeDecorator):
        kind = kind.impl_instance
    if isinstance(value, str) and "\0" in value:
        raise ValueError("PostgreSQL has no text with a NUL character.")
    if isinstance(value, Decimal) and abs(value.adjusted()) > 16_000:  # the digits it can store
        raise OverflowError(value)
    if isinstance(kind, sa.Integer):
        small, big = isinstance(kind, sa.SmallInteger), isinstance(kind, sa.BigInteger)
        limit = 2 ** (15 if small else 63 if big else 31)
        if not -limit <= value < limit:
            raise OverflowError(value)


async def _offset_page[T](
    session: AsyncSession, query: sa.Select[T], page: int, per_page: int, limit: int
) -> list[T]:
    offset = (page - 1) * per_page
    return [row[0] for row in await _fetch(session, query.limit(limit).offset(offset))]


async def _fetch(session: AsyncSession, query: sa.Select[Any]) -> Sequence[Any]:
    try:
        return (await session.execute(query)).all()
    except InvalidRequestError as exc:
        if "unique()" not in str(exc):
            raise
        raise ValueError(
            "A page can't load a list with a join, which repeats its rows. Use selectinload()."
        ) from exc


def _entity(query: sa.Select[Any]) -> tuple[Any, Mapper[Any]]:
    """Return the model, or alias of one, that the query selects."""
    entity = query.column_descriptions[0]["entity"]
    if entity is None:
        raise ValueError("The query must select a model.")
    return entity, cast("Mapper[Any]", sa.inspect(entity).mapper)


def _primary_key(query: sa.Select[Any]) -> list[InstrumentedAttribute[Any]]:
    entity, mapper = _entity(query)
    keys = (mapper.get_property_by_column(column).key for column in mapper.primary_key)
    return [getattr(entity, key) for key in keys]


def _sort_columns(
    query: sa.Select[Any], order_by: InstrumentedAttribute[Any] | None
) -> list[InstrumentedAttribute[Any]]:
    keys = _primary_key(query)
    if order_by is None:
        return keys
    if order_by.key in hidden_names(order_by.parent.mapper):
        raise ValueError(f"A cursor would show the values of the hidden column {order_by.key!r}.")
    same = (order_by.parent, order_by.key)
    return [order_by, *(key for key in keys if (key.parent, key.key) != same)]


def _cursor_values(columns: Sequence[Any], values: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(stored(column, value) for column, value in zip(columns, values, strict=True))


def _checked(column: Any, value: Any) -> Any:
    """Return a cursor's value for ``column``, or refuse it. It comes from the client."""
    named = column.type.enum_class if isinstance(column.type, sa.Enum) else None
    if named and isinstance(value, str) and value in named.__members__:
        return named[value]
    if isinstance(column.type, EnumValue):
        try:
            return column.type.enum_class(value)
        except ValueError as exc:
            raise InvalidCursorError("The cursor doesn't fit this list's sort column.") from exc
    if isinstance(column.type, sa.types.NullType):  # as SQLite returns it
        fits = isinstance(value, (int, float, str, bytes))
    else:
        expected = column.type.python_type
        fits = isinstance(value, (int, float) if expected is float else expected)
        fits = fits and isinstance(value, bool) == (expected is bool)
    if not fits:
        raise InvalidCursorError("The cursor doesn't fit this list's sort column.")
    return value


def _refused_by_type(exc: Exception) -> bool:
    """Return True if a column's type refused a value before it was sent to the database."""
    return isinstance(exc.__cause__, (ValueError, TypeError, LookupError))
