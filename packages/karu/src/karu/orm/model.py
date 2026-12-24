"""The base class and mixins for an app's SQLAlchemy models."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, ClassVar, NoReturn, dataclass_transform
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import (
    Mapped,
    MappedAsDataclass,
    column_property,
    mapped_column,
    relationship,
    synonym,
)

from karu.dates import now
from karu.orm.types import Numeric, TimeOfDay, UtcDateTime, Uuid
from karu.strings.ids import ulid, uuid7

__all__ = ["Model", "SoftDeletes", "Timestamps", "UlidKey", "Uuid7Key"]


@dataclass_transform(
    kw_only_default=True,
    eq_default=False,
    field_specifiers=(mapped_column, relationship, column_property, synonym),
)
class _KeywordDataclass(MappedAsDataclass, kw_only=True, eq=False, repr=False):
    """Tells type checkers that the generated ``__init__`` takes keywords only."""


class Model(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """What every model of an app shares. Use it with ``DeclarativeBase``, once per app::

        class Base(orm.Model, DeclarativeBase):
            pass

    A model is a dataclass with keyword arguments. Two models are equal only if they are the same
    object, so they can be used in sets.
    """

    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UtcDateTime,
        date: sa.Date,
        time: TimeOfDay,
        Decimal: Numeric,
        UUID: Uuid,
    }

    def __karu_json__(self) -> NoReturn:
        raise TypeError(
            f"{type(self).__name__} can't be turned into JSON yet. Pass the values to include."
        )

    def __repr__(self) -> str:
        """Show the loaded columns. Reading others would need the database."""
        state = sa.inspect(self, raiseerr=False)
        if state is None:
            return object.__repr__(self)
        loaded = [attr.key for attr in state.mapper.column_attrs if attr.key not in state.unloaded]
        return f"{type(self).__name__}({', '.join(f'{k}={getattr(self, k)!r}' for k in loaded)})"


def _created_or_now(context: Any) -> datetime:
    """Give a new row the same time in both columns."""
    created = context.get_current_parameters().get("created_at")
    return created if isinstance(created, datetime) else now()


class Timestamps(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """``created_at`` and ``updated_at``, for tables with ``timestamps_tz()``."""

    created_at: Mapped[datetime] = mapped_column(UtcDateTime, init=False, insert_default=now)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, init=False, insert_default=_created_or_now, onupdate=now
    )


def _new_uuid7() -> UUID:
    return UUID(uuid7())


class Uuid7Key(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """A UUIDv7 ``id``, known as soon as the object exists, for tables with ``uuid()``."""

    id: Mapped[UUID] = mapped_column(
        Uuid, primary_key=True, default_factory=_new_uuid7, insert_default=_new_uuid7
    )


class UlidKey(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """A ULID ``id``, known as soon as the object exists, for tables with ``ulid()``."""

    id: Mapped[str] = mapped_column(
        sa.String(26), primary_key=True, default_factory=ulid, insert_default=ulid
    )


class SoftDeletes(_KeywordDataclass, kw_only=True, eq=False, repr=False):
    """Keep deleted rows and hide them, for tables with ``soft_deletes_tz()``.

    ``session.delete()`` sets ``deleted_at``. Queries leave those rows out, unless they have
    ``execution_options(with_trashed=True)``. Set ``deleted_at`` to ``None`` to restore one.
    """

    deleted_at: Mapped[datetime | None] = mapped_column(UtcDateTime, init=False, default=None)
