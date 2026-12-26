"""Check that the finished SQL of a statement is limited to the current tenant.

``karu.orm.tenants`` adds the condition. This looks at the result while SQLAlchemy writes the SQL,
so it also sees the joins and subqueries that a mapping adds, and it costs nothing once the
statement is cached.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

import sqlalchemy as sa
from sqlalchemy.exc import DontWrapMixin
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.compiler import OPERATORS, DDLCompiler, SQLCompiler
from sqlalchemy.sql.dml import UpdateBase
from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, False_, Grouping, Label
from sqlalchemy.sql.selectable import SelectStatementGrouping
from sqlalchemy.types import TypeDecorator, TypeEngine

from karu._internal.scope import ignores_tenants

__all__ = [
    "CHECKED",
    "OWNED",
    "CurrentTenant",
    "TenantError",
    "check_tenants",
    "current_tenant",
    "explain",
    "home_of",
    "refuse_unlimited",
]

#: In ``Table.info``, the model that a table belongs to.
OWNED = "karu.tenant_owned"

#: The execution option of a session's statement. It holds the tables of the row that is reloaded.
CHECKED = "karu_reloaded_tables"


class TenantError(DontWrapMixin, RuntimeError):
    """No tenant was chosen, or code touched the rows of another one."""


def current_tenant(model: Any) -> Any:
    """Return the current tenant of a model, which must not be ``None``."""
    tenant = model.current_tenant()
    if tenant is None:
        raise TenantError(f"{model.__name__}.current_tenant() returned None instead of an error.")
    return tenant


class CurrentTenant(TypeDecorator[Any]):
    """Fills a parameter with the current tenant each time a statement is sent.

    The statement itself never holds a tenant, so a cached one can't carry it to someone else.
    """

    impl = sa.String  # replaced by the type of the model's column
    cache_ok = True

    def __init__(self, model: Any) -> None:
        super().__init__()
        self.model = model
        self.impl = model.__tenant_key__.type

    def process_bind_param(self, value: Any, dialect: sa.Dialect) -> Any:
        del value, dialect
        return current_tenant(self.model)

    def coerce_compared_value(self, op: Any, value: Any) -> TypeEngine[Any]:
        del op, value
        return self


class _Place(NamedTuple):
    """A part of FROM, which is a table or an alias, and the table that it brings."""

    source: Any
    table: sa.Table


class _Unlimited(NamedTuple):
    """A table in the finished SQL that isn't kept to the current tenant."""

    model: Any
    place: _Place
    use: Literal["read", "change", "move"]
    is_outermost: bool


@dataclass(slots=True)
class _Level:
    """One select(), insert(), update() or delete() of a statement."""

    #: The alias in the level above whose rows this select() finds, if a condition there can
    #: limit them as well as one here.
    alias: Any = None
    #: The table that it changes.
    target: Any = None
    named: dict[_Place, Any] = field(default_factory=dict)
    limited: set[_Place] = field(default_factory=set)
    #: The tables of child models, by the table of the parent that they are joined to.
    parents: dict[_Place, _Place] = field(default_factory=dict)
    finds_nothing: bool = False


class _TenantCompiler(SQLCompiler):
    """Notes which tables of tenants a statement names, and which of them it limits."""

    unlimited: tuple[_Unlimited, ...] = ()
    _levels: list[_Level]
    _aliases: dict[int, Any]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._levels = []
        self._aliases = {}
        super().__init__(*args, **kwargs)  # this already writes the SQL

    def visit_select(self, select_stmt: Any, *args: Any, **kw: Any) -> Any:
        level = _Level(alias=self._aliases.pop(id(select_stmt), None))
        return self._visit_level(super().visit_select, select_stmt, args, kw, level)

    def visit_insert(self, insert_stmt: Any, *args: Any, **kw: Any) -> Any:
        return self._visit_changes(super().visit_insert, insert_stmt, args, kw)

    def visit_update(self, update_stmt: Any, *args: Any, **kw: Any) -> Any:
        table = _plain(update_stmt.table)  # an alias is never limited, so it needs no look here
        if isinstance(table, sa.Table) and (model := table.info.get(OWNED)) is not None:
            column = sa.inspect(model).columns[model.__tenant_column__]
            parameters = () if self._levels else self.column_keys or ()
            keys = (*(update_stmt._values or ()), *parameters)
            changed = {getattr(key, "key", key) for key in keys}
            if not changed.isdisjoint({column.key, model.__tenant_column__}):
                self._refuse(model, _Place(table, table), "move")
        return self._visit_changes(super().visit_update, update_stmt, args, kw)

    def visit_delete(self, delete_stmt: Any, *args: Any, **kw: Any) -> Any:
        return self._visit_changes(super().visit_delete, delete_stmt, args, kw)

    def _visit_changes(self, visit: Any, statement: UpdateBase, args: Any, kw: Any) -> Any:
        level = _Level(target=_plain(statement.table))
        _name(level, statement.table, statement.table)
        return self._visit_level(visit, statement, args, kw, level)

    def _visit_level(self, visit: Any, statement: Any, args: Any, kw: Any, level: _Level) -> Any:
        self._levels.append(level)
        try:
            return visit(statement, *args, **kw)
        finally:
            self._levels.pop()
            self._close(level)

    def visit_table(self, table: Any, asfrom: bool = False, *args: Any, **kw: Any) -> Any:
        if asfrom and self._levels:
            alias = kw.get("enclosing_alias")
            of_table = alias is not None and _plain(alias.element) is _plain(table)
            _name(self._levels[-1], alias if of_table else table, table)
        return super().visit_table(table, asfrom, *args, **kw)

    def visit_alias(self, alias: Any, asfrom: bool = False, *args: Any, **kw: Any) -> Any:
        if asfrom:
            for part in _selects_with_the_rows_of(alias.element):
                self._aliases[id(part)] = alias
        return super().visit_alias(alias, asfrom, *args, **kw)

    def visit_join(self, join: Any, asfrom: bool = False, *args: Any, **kw: Any) -> Any:
        text = super().visit_join(join, asfrom, *args, **kw)
        if self._levels:
            self._look_at_join(self._levels[-1], join)
        return text

    def _look_at_join(self, level: _Level, join: Any) -> None:
        """Undo the conditions in ON that keep no rows out, and find the tables of children."""
        parts = list(_and_parts(join.onclause))
        if join.full or join.isouter:
            right = () if join.full else {_plain(source) for source in join.right._from_objects}
            for part in parts:
                level.limited -= {place for place in _limits_of(part) if place.source not in right}
        else:
            right = None
        if not join.full:
            for child, parent in _children_in(parts, level.named):
                if right is None or child.source in right:
                    level.parents[child] = parent

    def visit_binary(self, binary: Any, *args: Any, **kw: Any) -> Any:
        if self._levels:
            self._levels[-1].limited.update(_limits_of(binary))
        return super().visit_binary(binary, *args, **kw)

    def _generate_delimited_and_list(self, clauses: Any, **kw: Any) -> Any:
        """Write WHERE. SQLAlchemy shortens "false AND ..." to "false" in it."""
        if self._levels and any(
            isinstance(part, False_) for clause in clauses for part in _and_parts(clause)
        ):
            self._levels[-1].finds_nothing = True
        if len(clauses) > 1:
            clauses = [_closed(clause) for clause in clauses]
        return super()._generate_delimited_and_list(clauses, **kw)

    def _generate_delimited_list(self, elements: Any, separator: str, **kw: Any) -> Any:
        """Write the parts of an ``and_()``, which can be in ON or in WHERE."""
        if separator == OPERATORS[operators.and_]:
            elements = [_closed(element) for element in elements]
        return super()._generate_delimited_list(elements, separator, **kw)

    def visit_grouping(self, grouping: Any, *args: Any, **kw: Any) -> Any:
        text = super().visit_grouping(grouping, *args, **kw)
        if not isinstance(grouping, _Closed):
            return text
        if not text[1:-1].strip():
            return ""  # as without the brackets, where SQLAlchemy leaves an empty text() out
        # A comment at the end of raw SQL must not take the bracket and what follows along.
        return f"{text[:-1]}\n)" if "--" in text else text

    def _close(self, level: _Level) -> None:
        if level.finds_nothing:
            return
        for place, model in level.named.items():
            use = "change" if place.source is level.target else "read"
            root = place
            while use == "read" and root in level.parents:
                root = level.parents[root]
            if root in level.limited and root.table is home_of(level.named[root]):
                continue
            if root is not place and root in level.named:
                continue  # what happens to the parent's rows happens to these
            if level.alias is not None and self._levels and place.source is place.table:
                self._levels[-1].named[_Place(level.alias, place.table)] = model
                continue
            self._refuse(model, place, use)

    def _refuse(self, model: Any, place: _Place, use: Literal["read", "change", "move"]) -> None:
        found = _Unlimited(model, place, use, is_outermost=not self._levels)
        self.unlimited = (*self.unlimited, found)


def _plain(part: Any) -> Any:
    """Return a part of a statement without the notes of the ORM, which make copies unequal."""
    return part._deannotate()


def home_of(model: Any) -> Any:
    """Return the table with the tenant's column, which can be the one of a parent model."""
    return sa.inspect(model).columns[model.__tenant_column__].table


def _name(level: _Level, source: Any, table: Any) -> None:
    table = _plain(table)
    if isinstance(table, sa.Table) and (model := table.info.get(OWNED)) is not None:
        level.named[_Place(_plain(source), table)] = model


class _Closed(Grouping):
    """A condition in parentheses because of the raw SQL in it."""


def _closed(condition: Any) -> Any:
    """Put a condition with raw SQL in parentheses.

    SQLAlchemy doesn't, so an OR in ``text()`` would undo the conditions beside it, such as the one
    for the current tenant or for rows that aren't deleted.
    """
    has_brackets = isinstance(condition, Grouping) and not _is_raw(condition)
    if has_brackets or not any(map(_is_raw, visitors.iterate(condition))):
        return condition
    return _Closed(condition)


def _is_raw(part: Any) -> bool:
    """Return whether SQLAlchemy can't know which operators the SQL of ``part`` holds."""
    if hasattr(type(part), "_compiler_dispatcher"):  # set by sqlalchemy.ext.compiler
        return True
    if isinstance(part, sa.BinaryExpression):
        return isinstance(part.operator, operators.custom_op)
    if isinstance(part, sa.UnaryExpression):
        return isinstance(part.operator or part.modifier, operators.custom_op)
    return isinstance(part, sa.TextClause) or getattr(part, "is_literal", False)


def _and_parts(condition: Any) -> Iterator[Any]:
    """Return the conditions that must all be true for ``condition`` to be."""
    if isinstance(condition, Grouping):
        yield from _and_parts(condition.element)
    elif isinstance(condition, BooleanClauseList) and condition.operator is operators.and_:
        for part in condition.clauses:
            yield from _and_parts(part)
    else:
        yield condition


def _places_of(column: Any) -> Iterator[tuple[_Place, Any]]:
    """Return where a column comes from, with the column of the table itself."""
    source = getattr(column, "table", None)
    if source is None:
        return
    for base in column.base_columns:
        if isinstance(table := getattr(base, "table", None), sa.Table):
            yield _Place(_plain(source), table), base


def _limits_of(condition: Any) -> set[_Place]:
    """Return the tables that a condition for the current tenant is about."""
    right = getattr(condition, "right", None)
    if not isinstance(getattr(right, "type", None), CurrentTenant):
        return set()
    return {
        place
        for place, base in _places_of(condition.left)
        if (model := place.table.info.get(OWNED)) is not None
        and base is sa.inspect(model).columns[model.__tenant_column__]
    }


def _children_in(parts: list[Any], named: Any) -> Iterator[tuple[_Place, _Place]]:
    """Find the tables of child models that a join connects to the row of their parent."""
    pairs = {
        (left[0], right[0], left[1], right[1])
        for part in parts
        if isinstance(part, sa.BinaryExpression) and part.operator is operators.eq
        for one in _places_of(part.left)
        for other in _places_of(part.right)
        for left, right in ((one, other), (other, one))
    }
    for child, parent in {(pair[1], pair[0]) for pair in pairs}:
        model = named.get(child)
        mapper = None if model is None else sa.inspect(model)
        if mapper is None or mapper.inherit_condition is None or parent == child:
            continue
        wanted = [
            {part.left, part.right} if isinstance(part, sa.BinaryExpression) else None
            for part in _and_parts(mapper.inherit_condition)
        ]
        joined = [{pair[2], pair[3]} for pair in pairs if (pair[1], pair[0]) == (child, parent)]
        if all(want in joined for want in wanted):
            yield child, parent


def _selects_with_the_rows_of(element: Any) -> list[Any]:
    """Return the selects of a subquery whose rows a condition outside of it can limit.

    SQLAlchemy writes such subqueries for a child model that has an alias, and for the tables of
    ``ConcreteBase``. A function in them could have read other rows already.
    """
    if isinstance(element, Grouping | SelectStatementGrouping):
        return _selects_with_the_rows_of(element.element)
    if isinstance(element, sa.CompoundSelect):
        if element.keyword.name not in {"UNION", "UNION_ALL"}:
            return []
        return [part for each in element.selects for part in _selects_with_the_rows_of(each)]
    if not isinstance(element, sa.Select) or element._group_by_clauses or element._distinct:
        return []
    pages = (element._limit_clause, element._offset_clause, element._fetch_clause)
    if any(clause is not None for clause in pages):
        return []
    is_plain = all(
        isinstance(part, sa.ColumnClause | sa.Null | BindParameter)
        for column in element.selected_columns
        for part in _without_wrapper(column)
    )
    return [element] if is_plain else []


def _without_wrapper(column: Any) -> Iterator[Any]:
    if isinstance(column, Label | Grouping | sa.Cast | sa.TypeCoerce):
        inner = column.clause if isinstance(column, sa.Cast | sa.TypeCoerce) else column.element
        yield from _without_wrapper(inner)
    else:
        yield column


def check_tenants(engine: AsyncEngine) -> None:
    """Make the statements of ``engine`` note what they don't limit."""
    dialect = engine.sync_engine.dialect
    base = dialect.statement_compiler
    dialect.statement_compiler = type(f"Tenant{base.__name__}", (_TenantCompiler, base), {})


def refuse_unlimited(context: Any) -> None:
    """Raise a ``TenantError`` if a statement reaches the rows of other tenants."""
    compiled = context.compiled
    if isinstance(compiled, DDLCompiler):  # such as select().into()
        compiled = vars(compiled).get("sql_compiler")
    found: tuple[_Unlimited, ...] = getattr(compiled, "unlimited", ())
    if not found or ignores_tenants():
        return
    options = context.execution_options
    reloaded = options.get(CHECKED)
    for model, place, use, is_outermost in found:
        if is_outermost and use == "change" and reloaded is None and _is_flush(options, model):
            continue  # the listeners of the model check the row
        if is_outermost and reloaded and use == "read" and place.source in reloaded:
            continue  # by its primary key, for an object that the caller has already
        raise TenantError(explain(model.__name__, use))


def _is_flush(options: Any, model: Any) -> bool:
    """Return whether SQLAlchemy saves or deletes an object. It uses a cache of its own then."""
    return options.get("compiled_cache") is sa.inspect(model).base_mapper._compiled_cache


def explain(name: str, use: Literal["read", "change", "move"]) -> str:
    """Say why a statement is refused, and what to write instead."""
    if use == "move":
        return (
            f"This would move rows of {name} to another tenant. "
            "If that is right, use orm.all_tenants()."
        )
    if use == "change":
        return (
            f"This statement can't be limited to the current tenant of {name}. Load the rows and "
            "change them, save new ones with session.add(), or use orm.all_tenants()."
        )
    return (
        f"This statement reads {name} without being limited to the current tenant. Use the "
        f"attributes of {name}, and .select_from({name}) or .in_(select({name}.id)) where "
        "SQLAlchemy can't add the condition. Or use orm.all_tenants()."
    )
