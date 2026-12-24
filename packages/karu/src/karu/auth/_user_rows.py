"""How ``ModelUsers`` reads and writes the rows of a user model, of either kind."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, get_args
from uuid import UUID

from karu._internal.models import is_mapped
from karu.db.dialect import validate_identifier

__all__ = ["UserRows", "rows_of"]


class UserRows(Protocol):
    """A user model's table, seen through the model's fields."""

    def field(self, name: str) -> str:
        """Return the field that a column is stored in, or that has this name."""
        ...

    def owns(self, user: Any) -> bool:
        """Return whether this is where ``user`` was loaded from.

        The id of a user from another table would name someone else's row here.
        """
        ...

    async def find(self, db: Any, user_id: int | str) -> Any: ...

    async def find_by(self, db: Any, field: str, values: list[str]) -> list[Any]: ...

    async def update(self, db: Any, user: Any, field: str, new: Any, *, old: Any = None) -> bool:
        """Write one field, if it is ``old`` when that is given. Return whether a row changed."""
        ...

    def values(self, user: Any) -> dict[str, Any]:
        """Return the fields that are loaded, or were set."""
        ...

    async def save(self, db: Any, user: Any, changes: Mapping[str, Any]) -> None:
        """Write fields that already have their new value on ``user``."""
        ...


def rows_of(model_cls: type[Any]) -> UserRows:
    return _MappedRows(model_cls) if is_mapped(model_cls) else _ModelRows(model_cls)


def _typed_id(types: tuple[Any, ...], user_id: int | str) -> Any:
    """Convert an id to the key's type; None if it can't be one, such as another table's."""
    if type(user_id) in types:
        return user_id
    if str in types:
        return str(user_id)
    if int in types or UUID in types:
        kind = int if int in types else UUID
        try:
            return kind(user_id) if isinstance(user_id, str) else None
        except ValueError:
            return None
    return user_id


class _MappedRows:
    """The rows of a class mapped with SQLAlchemy."""

    def __init__(self, model_cls: type[Any]) -> None:
        self._model_cls = model_cls

    @property
    def _mapper(self) -> Any:
        return self._model_cls.__mapper__

    def field(self, name: str) -> str:
        fields = {column.name: field for field, column in self._mapper.columns.items()}
        return fields.get(name, name)

    def owns(self, user: Any) -> bool:
        # A query returns the rows of subclasses too, unless they are stored on their own.
        return type(user) is self._model_cls or (
            isinstance(user, self._model_cls) and not type(user).__mapper__.concrete
        )

    async def find(self, db: Any, user_id: int | str) -> Any:
        from karu.orm._records import find_by

        key = self._mapper.primary_key
        if len(key) != 1:
            raise TypeError(f"{self._model_cls.__name__} needs a primary key of one column.")
        typed = _typed_id((key[0].type.python_type,), user_id)
        found = [] if typed is None else await find_by(db, self._model_cls, key[0], [typed])
        return found[0] if found else None

    async def find_by(self, db: Any, field: str, values: list[str]) -> list[Any]:
        from karu.orm._records import find_by

        return await find_by(db, self._model_cls, getattr(self._model_cls, field), values)

    async def update(self, db: Any, user: Any, field: str, new: Any, *, old: Any = None) -> bool:
        from karu.orm._records import update_column

        if field not in self._mapper.columns:
            raise ValueError(f"{self._model_cls.__name__} has no column {field!r}.")
        return await update_column(db, user, field, new, old=old)

    def values(self, user: Any) -> dict[str, Any]:
        from karu.orm._records import loaded_columns

        return loaded_columns(user)

    async def save(self, db: Any, user: Any, changes: Mapping[str, Any]) -> None:
        from karu.orm._records import save_changes

        await save_changes(db, user, changes)


class _ModelRows:
    """The rows of a ``karu.model`` dataclass."""

    def __init__(self, model_cls: type[Any]) -> None:
        from karu import model

        self._model = model
        self._model_cls = model_cls
        self._spec = model.model_spec(model_cls)

    def field(self, name: str) -> str:
        fields = {column: field for field, column in self._spec.field_to_column.items()}
        return fields.get(name, validate_identifier(name))

    def owns(self, user: Any) -> bool:
        return type(user) is self._model_cls

    async def find(self, db: Any, user_id: int | str) -> Any:
        pk_type = self._spec.field_types.get(self._spec.pk_field)
        typed = _typed_id(get_args(pk_type) or (pk_type,), user_id)
        return None if typed is None else await self._model.find(self._model_cls, typed, db=db)

    def _column(self, field: str) -> str:
        return validate_identifier(str(self._spec.field_to_column.get(field, field)))

    async def find_by(self, db: Any, field: str, values: list[str]) -> list[Any]:
        query = self._model.query(self._model_cls, db=db)
        return await query.where_in(self._column(field), values).get()

    async def update(self, db: Any, user: Any, field: str, new: Any, *, old: Any = None) -> bool:
        row = db.table(self._spec.table).where(self._spec.pk_column, user.auth_id())
        column = self._column(field)
        if old is not None:
            row = row.where(column, old)
        if not await row.update({column: new}):
            return False
        if field in self._spec.field_to_column:
            setattr(user, field, new)
        return True

    def values(self, user: Any) -> dict[str, Any]:
        return {field: getattr(user, field) for field in self._spec.field_to_column}

    async def save(self, db: Any, user: Any, changes: Mapping[str, Any]) -> None:
        await self._model.update(user, dict(changes), db=db)
