"""How ``ModelUsers`` reads and writes the rows of a user model."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from karu._internal.models import is_mapped

__all__ = ["UserRows"]


def _typed_id(kind: type[Any], user_id: int | str) -> Any:
    """Convert an id to the key's type; None if it can't be one, such as another table's."""
    if type(user_id) is kind:
        return user_id
    if kind is str:
        return str(user_id)
    if kind in (int, UUID):
        try:
            return kind(user_id) if isinstance(user_id, str) else None
        except ValueError:
            return None
    return user_id


class UserRows:
    """A user model's table, seen through the model's fields."""

    def __init__(self, model_cls: type[Any]) -> None:
        if not is_mapped(model_cls):
            raise TypeError(f"Expected a class mapped with SQLAlchemy, got {model_cls!r}.")
        self._model_cls = model_cls

    @property
    def _mapper(self) -> Any:
        return self._model_cls.__mapper__

    def field(self, name: str) -> str:
        """Return the field that a column is stored in, or that has this name."""
        fields = {column.name: field for field, column in self._mapper.columns.items()}
        return fields.get(name, name)

    def has(self, field: str) -> bool:
        return field in self._mapper.columns

    def owns(self, user: Any) -> bool:
        """Return whether this is where ``user`` was loaded from.

        The id of a user from another table would name someone else's row here.
        """
        # A query returns the rows of subclasses too, unless they are stored on their own.
        return type(user) is self._model_cls or (
            isinstance(user, self._model_cls) and not type(user).__mapper__.concrete
        )

    async def find(self, db: Any, user_id: int | str) -> Any:
        from karu.orm._records import find_by

        key = self._mapper.primary_key
        if len(key) != 1:
            raise TypeError(f"{self._model_cls.__name__} needs a primary key of one column.")
        typed = _typed_id(key[0].type.python_type, user_id)
        found = [] if typed is None else await find_by(db, self._model_cls, key[0], [typed])
        return found[0] if found else None

    async def find_many(self, db: Any, user_ids: Sequence[int | str]) -> list[Any]:
        from karu.orm._records import find_by

        if not user_ids:
            return []
        key = self._mapper.primary_key
        if len(key) != 1:
            raise TypeError(f"{self._model_cls.__name__} needs a primary key of one column.")
        python_type = key[0].type.python_type
        typed = list(
            dict.fromkeys(
                value for raw in user_ids if (value := _typed_id(python_type, raw)) is not None
            )
        )
        if not typed:
            return []
        results: list[Any] = []
        chunk_size = 500
        for start in range(0, len(typed), chunk_size):
            results.extend(
                await find_by(db, self._model_cls, key[0], typed[start : start + chunk_size])
            )
        return results

    async def find_by(self, db: Any, field: str, values: list[str]) -> list[Any]:
        from karu.orm._records import find_by

        return await find_by(db, self._model_cls, getattr(self._model_cls, field), values)

    async def update(self, db: Any, user: Any, field: str, new: Any, *, old: Any = None) -> bool:
        """Write one field, if it is ``old`` when that is given. Return whether a row changed."""
        from karu.orm._records import update_column

        if not self.has(field):
            raise ValueError(f"{self._model_cls.__name__} has no column {field!r}.")
        return await update_column(db, user, field, new, old=old)

    def values(self, user: Any) -> dict[str, Any]:
        """Return the fields that are loaded, or were set."""
        from karu.orm._records import loaded_columns

        return loaded_columns(user)

    async def save(
        self, db: Any, user: Any, changes: Mapping[str, Any], *, unless_changed: str
    ) -> bool:
        """Write fields that already have their new value on ``user``.

        Return ``False`` if the row has another value than ``user`` in ``unless_changed``.
        """
        from karu.orm._records import save_changes

        return await save_changes(db, user, changes, unless_changed=unless_changed)
