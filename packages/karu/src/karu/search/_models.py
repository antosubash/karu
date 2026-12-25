"""The only place where ``karu.search`` reads model metadata and loads model rows."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from karu._internal.models import is_mapped
from karu._internal.scope import all_tenants

__all__ = [
    "changed_relations",
    "database_of",
    "declared_names",
    "find_record",
    "is_model",
    "model_batches",
    "owner_keys",
    "private_names",
    "record_key",
    "registered_classes",
    "search_relations",
]

# SQLite allows 32,766 values in one statement.
_KEYS_PER_QUERY = 500


def is_model(model_cls: type[Any]) -> bool:
    return is_mapped(model_cls)


def private_names(model_cls: type[Any]) -> frozenset[str]:
    """Return the names of hidden and encrypted fields, and of their columns."""
    if not is_mapped(model_cls):
        return frozenset()
    from karu.orm._output import hidden_names

    mapper: Any = model_cls.__mapper__
    names = hidden_names(mapper)
    return names | {mapper.columns[name].name for name in names if name in mapper.columns}


def registered_classes(app: Any, record: Any) -> list[type[Any]]:
    """Return the searchable models whose rows include ``record``'s.

    SQLAlchemy reads the rows of a subclass with those of its parents, so each registered one has
    the record in its index.
    """
    own = type(record)
    found = [cls for cls in own.__mro__ if cls in app._searchable_models and is_model(cls)]
    return [cls for cls in found if cls is own or not own.__mapper__.concrete]


def declared_names(model_cls: type[Any], attribute: str) -> tuple[str, ...]:
    """Return a tuple of names that a model declares, such as ``__search_relations__``."""
    names = getattr(model_cls, attribute, ())
    if isinstance(names, str) or not all(isinstance(name, str) for name in names):
        raise TypeError(f"{model_cls.__qualname__}.{attribute} must be a tuple of names.")
    return tuple(names)


def search_relations(model_cls: type[Any]) -> tuple[tuple[Any, ...], ...]:
    """Return each path in ``__search_relations__`` as the relationships that it follows."""
    paths: list[tuple[Any, ...]] = []
    for name in declared_names(model_cls, "__search_relations__"):
        if not is_mapped(model_cls):
            raise TypeError(
                f"{model_cls.__qualname__} declares __search_relations__ but is not a model."
            )
        mapper: Any = model_cls.__mapper__
        path: list[Any] = []
        for step in name.split("."):
            relation = mapper.relationships.get(step)
            if relation is None:
                raise ValueError(
                    f"{model_cls.__qualname__}.__search_relations__ names {name!r}, but "
                    f"{mapper.class_.__name__} has no relation {step!r}."
                )
            if relation.lazy in ("dynamic", "write_only"):
                raise ValueError(
                    f"{model_cls.__qualname__}.__search_relations__ names {name!r}, which can't "
                    f"be loaded because {step!r} is a {relation.lazy!r} relation."
                )
            path.append(relation)
            mapper = relation.mapper
        paths.append(tuple(path))
    return tuple(paths)


def changed_relations(record: Any, relation: Any) -> bool:
    """Whether ``record`` has ``relation`` and it was given other records."""
    import sqlalchemy as sa

    if not isinstance(record, relation.parent.class_):
        return False
    return sa.inspect(record).attrs[relation.key].history.has_changes()


def given_from_the_other_side(records: list[Any], relation: Any) -> list[Any]:
    """Return who got or lost one of ``records`` through the other side of ``relation``.

    A list that isn't loaded doesn't show this itself.
    """
    import sqlalchemy as sa

    back = relation.back_populates
    if not back:
        return []
    found = []
    for record in records:
        if isinstance(record, relation.mapper.class_):
            history = sa.inspect(record).attrs[back].history
            found += [
                other
                for other in (*(history.added or ()), *(history.deleted or ()))
                if isinstance(other, relation.parent.class_)
            ]
    return found


def owner_keys(
    session: Any, model_cls: Any, path: tuple[Any, ...], related: list[Any]
) -> set[tuple[Any, ...]]:
    """Return the keys of the rows of ``model_cls`` that reach one of ``related`` by ``path``."""
    import itertools

    import sqlalchemy as sa

    mapper = path[-1].mapper
    columns = [mapper.get_property_by_column(c).class_attribute for c in mapper.primary_key]
    found: set[tuple[Any, ...]] = set()
    for batch in itertools.batched(related, _KEYS_PER_QUERY):
        keys = [mapper.primary_key_from_instance(record) for record in batch]
        if len(columns) == 1:
            condition = columns[0].in_([key[0] for key in keys])
        else:
            condition = sa.tuple_(*columns).in_(keys)
        for relation in reversed(path):
            attribute = relation.class_attribute
            condition = attribute.any(condition) if relation.uselist else attribute.has(condition)
        # A trashed row still belongs to its owners.
        query = sa.select(*model_cls.__mapper__.primary_key).where(condition)
        with all_tenants():
            rows = session.execute(query.execution_options(with_trashed=True))
        found.update(tuple(row) for row in rows)
    return found


def record_key(record: Any) -> Any:
    """Return a record's primary key as JSON that keeps apart a ``UUID`` and its text."""
    from karu.orm._records import key_of

    return key_of(record)


def database_of(app: Any, record: Any) -> Any:
    """Return the database that ``record`` came from."""
    from karu.orm import _records as rows

    return rows.database_of(record) or app.db


async def find_record(app: Any, db: Any, model_cls: type[Any], key: Any) -> Any:
    """Return the current record for a ``record_key()``, or ``None``."""
    from karu.db import writer
    from karu.orm._records import find_by_key, relation_loads

    with all_tenants(), writer(db):  # a replica may not have the write yet
        load = relation_loads(search_relations(model_cls))
        return await find_by_key(db, model_cls, key, load=load)


async def model_batches(app: Any, model_cls: type[Any], size: int) -> AsyncIterator[list[Any]]:
    """Read all records that aren't soft-deleted, ``size`` at a time in key order."""
    from karu.orm._records import read_in_batches, relation_loads

    load = relation_loads(search_relations(model_cls))
    async for found in read_in_batches(app.db, model_cls, size, load=load):
        yield found
