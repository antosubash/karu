"""The form that creates or changes a record, made from the columns of its model."""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from functools import partial
from typing import Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from karu import jsonlib
from karu.dates import app_timezone, local
from karu.validation import FieldRule, validate_request
from karu.web import Request
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    StringConstraints,
    ValidationInfo,
    create_model,
    field_validator,
)
from pydantic import Field as Limits
from pydantic_core import PydanticKnownError, PydanticUndefined

from karu_admin.fields import Field, plain_type

__all__ = ["Form", "Input", "build", "form_of"]


_NOTHING = inspect.Parameter.empty


@dataclass(frozen=True, slots=True)
class Input:
    """A field of the form."""

    field: Field
    kind: str
    """What the page shows: ``text``, ``json``, ``choice``, or a type of ``<input>``."""

    attribute: str
    """The name in the Pydantic model."""

    required: bool
    nullable: bool
    choices: tuple[str, ...] = ()
    default: Any = None

    def text(self, value: Any) -> str:  # noqa: ANN401 - whatever a column holds
        """Return a value as the page writes it into the form."""
        if value is None:
            return ""
        if self.kind == "json":
            return jsonlib.dumps(value)
        match value:
            case bool():
                return "true" if value else "false"
            case Enum():
                return str(value.value)
            case datetime():
                return local(value).replace(tzinfo=None).isoformat(timespec="seconds")
            case time():
                return value.isoformat(timespec="seconds")
            case Decimal():
                return format(value, "f")
            case _:
                return str(value)

    def is_same(self, one: Any, other: Any) -> bool:  # noqa: ANN401
        """Return whether two values look the same in the form.

        A browser sends a value back without its microseconds, or with other line breaks. Saving
        that would change a field that nobody touched.
        """
        return _with_plain_lines(self.text(one)).strip() == (
            _with_plain_lines(self.text(other)).strip()
        )


@dataclass(frozen=True, slots=True)
class Form:
    """What a browser may send, and how the page asks for it."""

    model: type[BaseModel]
    inputs: tuple[Input, ...]

    async def read(self, request: Request, *rules: FieldRule) -> dict[str, Any]:
        """Validate what the browser sent, and return the values by the name of their column.

        A field that was left empty is not among them if its column has a default.
        """
        sent = await validate_request(request, self.model, *rules)
        values = [(item, getattr(sent, item.attribute)) for item in self.inputs]
        return {
            item.field.name: value for item, value in values if value is not None or item.nullable
        }


def form_of(
    model: type[Any], fields: Iterable[Field], own: type[BaseModel] | None, *, creating: bool
) -> Form:
    """Return the form for a model: the app's own, or one for what the constructor takes.

    The constructor of an ``orm.Model`` leaves out what the app or the database fills in, such as
    ``id`` and ``created_at``. A form that can't work raises a ``ValueError``.
    """
    known = {field.name: field for field in fields}
    if own is None:
        form = _derived_form(model, known.values(), creating=creating)
    else:
        form = Form(own, tuple(_own_input(model, own, known, name) for name in own.model_fields))
    asked = {item.field.name for item in form.inputs}
    if creating and (missing := sorted(_needed(model) - asked)):
        raise ValueError(
            f"The panel can't create a {model.__name__}: its constructor needs {missing[0]!r}, "
            "which the form doesn't have."
        )
    return form


def build(model: type[Any], values: Mapping[str, Any]) -> Any:  # noqa: ANN401
    """Return a new record. An app's own form can have fields that the constructor doesn't take."""
    parameters = _parameters(model)
    taken = {name for name in values if parameters is None or name in parameters}
    record = model(**{name: values[name] for name in taken})
    for name in values.keys() - taken:
        setattr(record, name, values[name])
    return record


def _derived_form(model: type[Any], fields: Iterable[Field], *, creating: bool) -> Form:
    inputs: list[Input] = []
    types: dict[str, Any] = {}
    blanks: dict[str, str | None] = {}
    for field in fields:
        column = _column(model, field.name)
        if column is None or not _is_for_people(model, field.name, column, creating=creating):
            continue
        if (described := _describe(field)) is None:
            continue
        kind, annotation, choices = described
        default = _default(column)
        has_default = column.default is not None or column.server_default is not None
        if (parameters := _parameters(model)) is not None:
            has_default = (
                has_default or parameters[field.name].default is not inspect.Parameter.empty
            )
        optional = column.nullable or (creating and has_default)
        blank = "" if default == "" else None  # such a column is never NULL, but can be empty
        item = Input(
            field=field,
            kind=kind,
            attribute=f"value_{field.name}",  # a plain name could be one of Pydantic's own
            required=not optional and blank is None,
            nullable=bool(column.nullable),
            choices=choices,
            default=default,
        )
        inputs.append(item)
        accepted = annotation | None if optional else annotation
        default = Limits(alias=field.name, default=... if item.required else blank)
        types[item.attribute] = (accepted, default)
        blanks[item.attribute] = blank
    labels = {item.field.name: item.field.label for item in inputs}

    class DerivedForm(BaseModel):
        @classmethod
        def labels(cls) -> dict[str, str]:
            return labels

        @field_validator("*", mode="before")
        @classmethod
        def replace_blank(cls, value: Any, info: ValidationInfo) -> Any:  # noqa: ANN401
            return blanks[info.field_name or ""] if value in ("", None) else value

    made = create_model(f"{model.__name__}Form", __base__=DerivedForm, **types)
    return Form(made, tuple(inputs))


def _own_input(model: type[Any], own: type[BaseModel], known: dict[str, Field], name: str) -> Input:
    info, column = own.model_fields[name], None
    if name in known:
        column = _column(model, name)
    if column is None:
        raise ValueError(f"{own.__name__}.{name} is not a column of {model.__name__} to show.")
    if info.validation_alias not in (None, name):
        raise ValueError(f"{own.__name__}.{name} has an alias. Forms of the panel use names.")
    kind, _annotation, choices = _describe(known[name]) or ("text", Any, ())
    default = _default(column) if info.default is PydanticUndefined else info.default
    return Input(
        field=known[name],
        kind=kind,
        attribute=name,
        required=info.is_required(),
        nullable=bool(column.nullable),
        choices=choices,
        default=default,
    )


def _column(model: type[Any], name: str) -> sa.Column[Any] | None:
    """Return the column of an attribute, or None if the database works it out."""
    column = sa.inspect(model).column_attrs[name].columns[0]
    return column if isinstance(column, sa.Column) and column.computed is None else None


def _is_for_people(model: type[Any], name: str, column: sa.Column[Any], *, creating: bool) -> bool:
    """Return whether a person fills in the column, and not the app or the database."""
    if column is sa.inspect(model).polymorphic_on or (column.primary_key and not creating):
        return False
    if (parameters := _parameters(model)) is not None:
        return name in parameters and (not column.primary_key or name in _needed(model))
    # A constructor that takes everything doesn't tell.
    filled = column.default is not None or column.server_default is not None
    return not (
        column.onupdate is not None
        or (column.primary_key and (filled or column is column.table.autoincrement_column))
        or (filled and isinstance(column.type, sa.DateTime))
    )


def _parameters(model: type[Any]) -> Mapping[str, inspect.Parameter] | None:
    """Return what the constructor takes, or None if it takes everything."""
    parameters = inspect.signature(model).parameters
    return None if any(p.kind is p.VAR_KEYWORD for p in parameters.values()) else parameters


def _needed(model: type[Any]) -> set[str]:
    """Return what the constructor can't do without."""
    return {name for name, p in (_parameters(model) or {}).items() if p.default is p.empty}


def _default(column: sa.Column[Any]) -> Any:  # noqa: ANN401 - whatever a column holds
    default = column.default
    return default.arg if isinstance(default, sa.ColumnDefault) and default.is_scalar else None


def _describe(field: Field) -> tuple[str, Any, tuple[str, ...]] | None:
    """Return how to ask for a value, what Pydantic accepts, and the choices, if any.

    None is for a type that the form has no field for, such as a file in the database.
    """
    kind = plain_type(field.column)
    if isinstance(kind, sa.JSON):
        return "json", Annotated[Any, BeforeValidator(_read_json)], ()
    if isinstance(kind, sa.Enum) and not kind.enum_class:
        names = tuple(kind.enums)
        return "choice", Annotated[str, AfterValidator(partial(_one_of, names))], names
    try:
        python = field.column.type.python_type
    except NotImplementedError:
        return None
    if issubclass(python, Enum):
        members = {str(member.value): member for member in python}
        pick = BeforeValidator(lambda value: members.get(value, value))
        return "choice", Annotated[python, pick], tuple(members)
    if python is bool:
        return "choice", bool, ("true", "false")
    if python is str:
        limits = StringConstraints(max_length=kind.length)
        return "text", Annotated[str, limits, BeforeValidator(_with_plain_lines)], ()
    if python is int:
        small, big = isinstance(kind, sa.SmallInteger), isinstance(kind, sa.BigInteger)
        limit = 2 ** (15 if small else 63 if big else 31)
        return "number", Annotated[int, Limits(ge=-limit, le=limit - 1)], ()
    if python is Decimal:
        digits = Limits(max_digits=kind.precision, decimal_places=kind.scale)
        return "decimal", Annotated[Decimal, digits], ()
    if python is datetime:
        aware = AfterValidator(partial(_read_moment, keep_zone=bool(kind.timezone)))
        return "datetime-local", Annotated[datetime, aware], ()
    simple: dict[type[Any], tuple[str, Any]] = {
        float: ("decimal", Annotated[float, Limits(allow_inf_nan=False)]),
        date: ("date", date),
        time: ("time", time),
        UUID: ("line", UUID),
    }
    return (*simple[python], ()) if python in simple else None


def _one_of(choices: tuple[str, ...], value: str) -> str:
    if value not in choices:
        expected = ", ".join(map(repr, choices))
        raise PydanticKnownError("enum", {"expected": expected})
    return value


def _read_moment(value: datetime, *, keep_zone: bool) -> datetime:
    """Read a time without a zone as the page shows it, in the time zone of the app."""
    try:
        moment = value if value.tzinfo else value.replace(tzinfo=app_timezone())
        moment = moment.astimezone(UTC)
    except OverflowError as exc:
        raise PydanticKnownError("datetime_parsing", {"error": "year is out of range"}) from exc
    return moment if keep_zone else moment.replace(tzinfo=None)


def _read_json(value: Any) -> Any:  # noqa: ANN401
    if not isinstance(value, str):
        return value
    try:
        return jsonlib.loads(value)
    except ValueError as exc:
        raise PydanticKnownError("json_invalid", {"error": str(exc)}) from exc


def _with_plain_lines(text: Any) -> Any:  # noqa: ANN401
    """Undo how browsers send line breaks."""
    return text.replace("\r\n", "\n") if isinstance(text, str) else text
