"""The base class and mixins for an app's SQLAlchemy models."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar, dataclass_transform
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
from karu.orm._output import Output
from karu.orm.types import EnumValue, Numeric, TimeOfDay, UtcDateTime, Uuid
from karu.strings.ids import ulid, uuid7

__all__ = ["Model", "SoftDeletes", "Timestamps", "UlidKey", "Uuid7Key"]

if TYPE_CHECKING:
    from sqlalchemy.orm.decl_api import DCTransformDeclarative as _DataclassMeta
else:
    # A checker can't follow ``type(...)`` as a base, and mypy then finds a metaclass conflict.
    _DataclassMeta = type(MappedAsDataclass)


@dataclass_transform(
    kw_only_default=True,
    eq_default=False,
    field_specifiers=(mapped_column, relationship, column_property, synonym),
)
class _KeywordOnly(_DataclassMeta):
    """Tells type checkers that the generated ``__init__`` takes keywords only.

    SQLAlchemy's metaclass says otherwise, and some checkers prefer it to a decorated class.
    """


class _KeywordDataclass(
    MappedAsDataclass, metaclass=_KeywordOnly, kw_only=True, eq=False, repr=False
):
    pass


class Model(Output, _KeywordDataclass, kw_only=True, eq=False, repr=False):
    """What every model of an app shares. Use it with ``DeclarativeBase``, once per app::

        class Base(orm.Model, DeclarativeBase):
            pass

    A model is a dataclass with keyword arguments. Two models are equal only if they are the same
    object, so they can be used in sets. JSON and logs leave out columns that are marked with
    ``info=orm.HIDDEN`` or encrypted. A URL takes a model in place of its key, which is the
    primary key or the attribute that ``__route_key__`` names.
    """

    #: ``Any``, so that a model may say ``ClassVar[str]``: a type checker refuses to narrow it.
    __route_key__: ClassVar[Any] = None

    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: UtcDateTime,
        date: sa.Date,
        time: TimeOfDay,
        Decimal: Numeric,
        UUID: Uuid,
        Enum: EnumValue(),
        # Karu's id() and big_integer() columns are 64 bits. SQLite has one kind of integer.
        int: sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
    }

    def route_key_name(self) -> str:
        """Return the route parameter that ``url_for`` puts this model in."""
        return type(self).__route_key__ or sa.inspect(type(self)).primary_key[0].name

    def route_key(self) -> str | int:
        """Return what ``url_for`` writes into a URL for this model."""
        mapper = sa.inspect(type(self))
        name = type(self).__route_key__
        if name is None:
            if len(mapper.primary_key) != 1:
                raise TypeError(f"{type(self).__name__} needs __route_key__ to be put in a URL.")
            name = mapper.get_property_by_column(mapper.primary_key[0]).key
        value = getattr(self, name)
        if value is None:
            raise ValueError(f"{type(self).__name__}.{name} is None; cannot build a URL.")
        return value if isinstance(value, str | int) else str(value)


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
