"""Immutable Factory for models and raw tables with local Faker seeding."""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self, cast

from karu._internal.hashable import hashable_key
from karu._internal.models import is_mapped
from karu.factory._faker import make_fake
from karu.factory._helpers import (
    StateItem,
    _apply_state,
    _extract_pk,
    _new_model,
    _resolve_pk_name,
    _warn_counted,
)
from karu.strings.case import snake
from karu.strings.inflect import singular

if TYPE_CHECKING:
    from faker import Faker

__all__ = ["Factory"]

type SequenceItem = Mapping[str, Any] | Callable[[int], Mapping[str, Any]]
_UNIQUE_MAX_ATTEMPTS = 100


@dataclass(frozen=True, slots=True)
class _ParentSpec:
    target: Any
    relation: str | None = None
    foreign_key: str | None = None
    parent_pk: str | None = None


@dataclass(frozen=True, slots=True)
class _HasSpec:
    factory: Factory[Any]
    count: int = 1
    relation: str | None = None
    foreign_key: str | None = None


def _infer_fk(target: Any, relation: str | None = None) -> str:
    if relation:
        return f"{snake(relation)}_id"
    if isinstance(target, Factory):
        if target._model is not None:
            return f"{snake(target._model.__name__)}_id"
        if target._table is not None:
            return f"{snake(singular(target._table))}_id"
    return f"{snake(type(target).__name__)}_id"


class Factory[M]:
    """Makes models, or rows of a table, with made-up values. Every method returns a new factory.

    >>> class PostFactory(Factory[Post]):
    ...     model = Post
    ...
    ...     def definition(self, fake: Faker) -> dict[str, Any]:
    ...         return {"title": fake.sentence(), "body": fake.paragraph()}

    ``await PostFactory().create(title="Hello")`` saves one, ``.count(3).create_many()`` saves
    three, and ``make()`` and ``make_many()`` don't save. ``fake`` is a Faker instance.
    """

    model: type[Any] | None = None
    table: str | None = None

    def __init__(
        self,
        *,
        model: type[Any] | None = None,
        table: str | None = None,
        definition_fn: Callable[[Any], Mapping[str, Any]] | None = None,
        pk: str | None = "id",
    ) -> None:
        self._model: type[Any] | None = model if model is not None else type(self).model
        self._table: str | None = table if table is not None else type(self).table
        self._definition_fn = definition_fn
        self._pk: str | None = pk
        self._count: int | None = None
        self._states: tuple[StateItem, ...] = ()
        self._sequence: tuple[SequenceItem, ...] = ()
        self._seed: int | None = None
        self._unique_fields: tuple[str, ...] = ()
        self._parents: tuple[_ParentSpec, ...] = ()
        self._children: tuple[_HasSpec, ...] = ()

    @classmethod
    def for_model(
        cls,
        model_cls: type[M],
        definition: Callable[[Any], Mapping[str, Any]],
    ) -> Factory[M]:
        return cls(model=model_cls, definition_fn=definition)

    @classmethod
    def for_table(
        cls,
        table: str,
        definition: Callable[[Any], Mapping[str, Any]],
        *,
        pk: str | None = "id",
    ) -> Factory[dict[str, Any]]:
        return cast(Factory[dict[str, Any]], cls(table=table, definition_fn=definition, pk=pk))

    def definition(self, fake: Faker) -> dict[str, Any]:
        """The values of one row. Leave out what the caller has to give, such as a foreign key."""
        if self._definition_fn is not None:
            return dict(self._definition_fn(fake))
        raise NotImplementedError(
            f"{type(self).__qualname__} must override definition(fake) or pass definition_fn."
        )

    def _clone(self, **updates: Any) -> Self:
        clone = copy.copy(self)
        for attr, value in updates.items():
            setattr(clone, attr, value)
        return clone

    def count(self, n: int) -> Self:
        """How many :meth:`make_many` and :meth:`create_many` return."""
        if isinstance(n, bool) or n < 0:
            raise ValueError(f"Factory count must be >= 0, got {n!r}.")
        return self._clone(_count=n)

    def state(self, overrides_or_fn: StateItem | None = None, /, **kwargs: Any) -> Self:
        """Change values, e.g. ``state(published_at=now())``, or by position with
        ``state(lambda index: {"title": f"Post {index}"})``.

        Give a usual state a name: ``def published(self) -> Self: return self.state(...)``.
        """
        states = list(self._states)
        if overrides_or_fn is not None:
            states.append(overrides_or_fn)
        if kwargs:
            states.append(kwargs)
        if overrides_or_fn is None and not kwargs:
            raise TypeError("state() requires a mapping/callable or keyword overrides.")
        return self._clone(_states=tuple(states))

    def sequence(self, *items: SequenceItem) -> Self:
        """Take turns: ``count(4).sequence({"role": "admin"}, {"role": "member"})``."""
        if not items:
            raise ValueError("sequence() requires at least one item.")
        return self._clone(_sequence=tuple(items))

    def with_seed(self, seed: int) -> Self:
        """Make the same values each time."""
        return self._clone(_seed=seed)

    def unique(self, field_name: str) -> Self:
        """Never repeat a value of this field within one ``create_many()`` or ``make_many()``."""
        if field_name in self._unique_fields:
            return self._clone()
        return self._clone(_unique_fields=(*self._unique_fields, field_name))

    def for_parent(
        self,
        parent_or_factory: Any,
        *,
        relation: str | None = None,
        foreign_key: str | None = None,
        parent_pk: str | None = None,
    ) -> Self:
        """Give each row a parent, one that exists or one that a factory makes for all of them.

        ``PostFactory().for_parent(user)`` sets ``user_id``, from the name of the parent's class.
        ``PostFactory().for_parent(UserFactory(), relation="author")`` sets ``author_id``.
        """
        spec = _ParentSpec(parent_or_factory, relation, foreign_key, parent_pk)
        return self._clone(_parents=(*self._parents, spec))

    def has(
        self,
        child_factory: Factory[Any],
        count: int = 1,
        *,
        relation: str | None = None,
        foreign_key: str | None = None,
    ) -> Self:
        """Also make ``count`` children of each row, when it is saved.

        ``UserFactory().has(PostFactory(), 3, relation="author")`` saves a user with three posts
        whose ``author_id`` is the user. Without ``relation`` it is ``user_id``.
        """
        if isinstance(count, bool) or count < 0:
            raise ValueError(f"has() count must be >= 0, got {count!r}.")
        spec = _HasSpec(child_factory, count=count, relation=relation, foreign_key=foreign_key)
        return self._clone(_children=(*self._children, spec))

    def _build_attrs(
        self, idx: int, fake: Any, seen_unique: dict[str, set[Any]],
        parent_fks: dict[str, Any], overrides: Mapping[str, Any],
    ) -> dict[str, Any]:  # fmt: skip
        for _ in range(_UNIQUE_MAX_ATTEMPTS):
            attrs = dict(self.definition(fake))
            for st in self._states:
                attrs.update(_apply_state(st, idx, fake))
            if self._sequence:
                seq_item = self._sequence[idx % len(self._sequence)]
                seq_data: Mapping[str, Any] = (
                    seq_item if isinstance(seq_item, Mapping) else seq_item(idx)
                )
                attrs.update(seq_data)
            attrs.update(parent_fks)
            attrs.update(overrides)
            has_collision = any(
                f in attrs and hashable_key(attrs[f]) in seen_unique[f] for f in self._unique_fields
            )
            if not has_collision:
                for f in self._unique_fields:
                    if f in attrs:
                        seen_unique[f].add(hashable_key(attrs[f]))
                return attrs
        raise RuntimeError(f"Could not generate unique value after {_UNIQUE_MAX_ATTEMPTS} tries.")

    def _instantiate(self, attrs: dict[str, Any]) -> M:
        if self._model is not None:
            try:
                return cast(M, _new_model(self._model, attrs))
            except TypeError as exc:
                exc.add_note(f"{self._label()} gave {sorted(attrs)}; compare it with the model.")
                raise
        if self._table is not None:
            return cast(M, dict(attrs))
        raise TypeError("Factory must specify a model or table.")

    def _label(self) -> str:
        own = type(self).__qualname__
        return own if type(self) is not Factory else f"The factory of {self._model!r}"

    def make(self, overrides_map: Mapping[str, Any] | None = None, /, **overrides: Any) -> M:
        """Build one ``M``; after ``count(n)`` use :meth:`make_many` (list form deprecated)."""
        merged = {**overrides_map, **overrides} if overrides_map is not None else overrides
        built = self._make_all(merged)
        if self._count is None:
            return built[0]
        _warn_counted("make")
        return cast(M, built)

    def make_many(
        self, overrides_map: Mapping[str, Any] | None = None, /, **overrides: Any
    ) -> list[M]:
        """Build ``count(n)`` instances (one when no count was set) as a typed list."""
        merged = {**overrides_map, **overrides} if overrides_map is not None else overrides
        return self._make_all(merged)

    def _make_all(self, overrides: Mapping[str, Any]) -> list[M]:
        fake = make_fake(self._seed)
        seen_unique: dict[str, set[Any]] = {f: set() for f in self._unique_fields}
        parent_fks: dict[str, Any] = {
            (p.foreign_key or _infer_fk(p.target, p.relation)): _extract_pk(
                p.target, p.parent_pk, explicit=p.parent_pk is not None
            )
            for p in self._parents
            if not isinstance(p.target, Factory)
        }
        total = 1 if self._count is None else self._count
        return [
            self._instantiate(self._build_attrs(i, fake, seen_unique, parent_fks, overrides))
            for i in range(total)
        ]

    async def _persist_one(self, db: Any, attrs: dict[str, Any]) -> Any:
        if self._table is not None:
            if self._pk is None:
                await db.table(self._table).insert(attrs)
                return dict(attrs)
            pk = self._pk
            res = await db.table(self._table).insert(attrs, returning=(pk,))
            row_id = res.rows[0].get(pk) if res.rows else res.lastrowid
            if row_id is not None:
                row = await db.table(self._table).use_writer().where(pk, row_id).first()
                return dict(row) if row is not None else {**attrs, pk: row_id}
            return dict(attrs)
        raise TypeError(
            f"Factory for {self._model!r} requires a model class or Factory.for_table()."
        )

    def _require_pk_name(self, context: str) -> str:
        if self._pk is None:
            raise ValueError(f"Cannot {context} for keyless factory (pk=None).")
        return self._pk

    @staticmethod
    def _unpack_create_args(
        overrides_or_db: Any, db: Any, overrides: dict[str, Any]
    ) -> tuple[Any, dict[str, Any]]:
        if overrides_or_db is None:
            return db, overrides
        if isinstance(overrides_or_db, Mapping):
            return db, {**overrides_or_db, **overrides}
        if db is not None:
            raise TypeError("Got multiple values for parameter 'db'.")
        return overrides_or_db, overrides

    async def create(
        self,
        overrides_or_db: Mapping[str, Any] | Any = None,
        /,
        *,
        db: Any = None,
        **overrides: Any,
    ) -> M:
        """Persist one ``M``; after ``count(n)`` use :meth:`create_many` (list deprecated)."""
        resolved_db, merged = self._unpack_create_args(overrides_or_db, db, overrides)
        created = await self._create_all(resolved_db, merged)
        if self._count is None:
            return created[0]
        _warn_counted("create")
        return cast(M, created)

    async def create_many(
        self,
        overrides_or_db: Mapping[str, Any] | Any = None,
        /,
        *,
        db: Any = None,
        **overrides: Any,
    ) -> list[M]:
        """Persist ``count(n)`` instances (one when no count was set) as a typed list."""
        resolved_db, merged = self._unpack_create_args(overrides_or_db, db, overrides)
        return await self._create_all(resolved_db, merged)

    async def _create_all(self, db: Any, overrides: Mapping[str, Any]) -> list[M]:
        if db is None:
            from karu.db import current as current_db

            db = current_db("Factory.create()", hint="pass `db=` to `create()`")
        # A failure takes back the parents and children too.
        async with db.transaction() if is_mapped(self._model) else contextlib.nullcontext():
            return await self._save_all(db, overrides)

    async def _save_all(self, db: Any, overrides: Mapping[str, Any]) -> list[M]:
        if self._children:
            self._require_pk_name("attach children via has()")
        for p in self._parents:
            if isinstance(p.target, Factory):
                p.target._require_pk_name("use parent in for_parent()")
            elif _extract_pk(p.target, p.parent_pk, explicit=p.parent_pk is not None) is None:
                pk = _resolve_pk_name(p.target, p.parent_pk, explicit=p.parent_pk is not None)
                raise ValueError(f"Parent object is missing primary key {pk!r}.")
        fake = make_fake(self._seed)
        seen_unique: dict[str, set[Any]] = {f: set() for f in self._unique_fields}
        parent_fks: dict[str, Any] = {}
        for p in self._parents:
            pk_name = p.parent_pk or (p.target._pk if isinstance(p.target, Factory) else "id")
            parent_obj = await p.target.create(db=db) if isinstance(p.target, Factory) else p.target
            if isinstance(parent_obj, list):
                if not parent_obj:
                    raise ValueError("Parent factory created 0 records.")
                parent_obj = parent_obj[0]
            fk_name = p.foreign_key or _infer_fk(p.target, p.relation)
            parent_fks[fk_name] = _extract_pk(parent_obj, pk_name, explicit=p.parent_pk is not None)
        total = 1 if self._count is None else self._count
        rows = (
            self._build_attrs(i, fake, seen_unique, parent_fks, overrides) for i in range(total)
        )
        if self._model is not None:
            if not is_mapped(self._model):
                raise TypeError(
                    f"create() can't save {self._model.__name__}: use a SQLAlchemy model "
                    "or Factory.for_table()."
                )
            created = [self._instantiate(attrs) for attrs in rows]
            async with db.session() as session:
                session.add_all(created)
            for record in created:
                await self._create_children(db, record)
            return created
        created = []
        for attrs in rows:
            record = await self._persist_one(db, attrs)
            await self._create_children(db, record)
            created.append(record)
        return created

    async def _create_children(self, db: Any, record: Any) -> None:
        for child in self._children:
            fk = child.foreign_key or _infer_fk(self, child.relation)
            pk_val = _extract_pk(record, self._pk or "id")
            await child.factory.count(child.count).create_many(db=db, **{fk: pk_val})
