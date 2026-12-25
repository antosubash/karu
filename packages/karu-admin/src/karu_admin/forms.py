"""The form that creates or changes a record, made from the columns of its model."""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from functools import partial
from math import isfinite
from typing import Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from karu import jsonlib
from karu.dates import app_timezone, local
from karu.i18n import gettext as _
from karu.orm import Numeric
from karu.validation import FieldRule, ValidationError, validate
from karu.web import Request
from pydantic import AfterValidator, BaseModel, create_model
from pydantic import Field as Limits
from pydantic_core import PydanticKnownError, PydanticUndefined

from karu_admin.fields import Field, plain_type

__all__ = ["Form", "Input", "build", "form_of"]


_LEAVE_OUT = object()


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
    choices: Mapping[str, Any]
    convert: Callable[[str], Any]
    default: Any = None
    blank: Any = None
    """What an empty field means. ``_LEAVE_OUT`` is for a field that then gets its default."""

    has_default: bool = False
    """Whether a new record can be made without a value."""

    is_fixed: bool = False
    """Whether the app's own form has the field, but the record keeps its value."""

    @property
    def name(self) -> str:
        """Return the name of the column, which the form and its errors use."""
        return self.field.name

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
            case float() | Decimal() if not isfinite(value):
                return ""  # browsers show nothing for it
            case Decimal():
                return format(value, "f")
            case _:
                return str(value)

    def read(self, text: str) -> Any:  # noqa: ANN401 - for Pydantic to check
        """Return what a text from the form stands for, where Pydantic can't know it."""
        if not text.strip():
            return self.blank
        text = _with_plain_lines(text)
        if self.kind == "json":
            return jsonlib.loads(text)
        if self.kind == "datetime-local":
            return self._moment(datetime.fromisoformat(text))
        if self.choices:
            return self.choices.get(text, text)
        try:
            return self.convert(text)
        except (ValueError, ArithmeticError):
            return text  # Pydantic explains best what is wrong with it

    def mark(self, text: str) -> str:
        """Return the same mark for a text and for what comes back if nobody touches it."""
        plain = _with_plain_lines(text).strip()
        if self.kind in ("time", "datetime-local") and plain.count(":") == 2:
            plain = plain.removesuffix(":00")  # as browsers do
        return hashlib.sha256(plain.encode(errors="replace")).hexdigest()[:16]

    def _moment(self, value: datetime) -> datetime:
        """Read a time without a zone as the page shows it, in the time zone of the app."""
        moment = value if value.tzinfo else value.replace(tzinfo=app_timezone())
        moment = moment.astimezone(UTC)
        return moment if plain_type(self.field.column).timezone else moment.replace(tzinfo=None)


@dataclass(frozen=True, slots=True)
class Form:
    """What a browser may send, and how the page asks for it."""

    model: type[BaseModel]
    inputs: tuple[Input, ...]
    is_own: bool
    """Whether the app wrote the model. It then sees every field, also if only one changed."""

    async def read_new(
        self, request: Request, sent: Mapping[str, str], *rules: FieldRule
    ) -> dict[str, Any]:
        """Validate a new record, and return its values by the name of their column.

        A field that was left empty is not among them if the model has a default for it.
        """
        given = _read_all(self.inputs, sent)
        checked = await validate(self.model, given, *rules, request=request)
        values = {}
        for item in self.inputs:
            value = _value_of(item, checked)
            if item.name not in given and (value is None or not self.is_own) and item.has_default:
                continue
            values[item.name] = _refuse_none(item, value)
        return values

    async def read_changes(
        self,
        request: Request,
        sent: Mapping[str, str],
        shown: Mapping[str, str],
        record: object,
        *rules: FieldRule,
    ) -> dict[str, Any]:
        """Validate the fields that someone changed, and return the values to save.

        ``shown`` is what ``marks()`` returned for the page. A field that nobody touched is neither
        checked nor saved: its value can be older than the form's rules, or someone else can have
        changed it since. Only the app's own form gets such a field, with the record's value.
        """
        touched = [
            item
            for item in self.inputs
            if item.name in sent
            and not item.is_fixed
            and item.mark(sent[item.name]) != shown.get(item.name)
        ]
        given = _read_all(touched, sent)
        others = [item for item in self.inputs if item not in touched] if self.is_own else []
        # A copy, or a form that changes a list in place would change the record as well.
        given |= {item.name: deepcopy(getattr(record, item.name)) for item in others}
        checked = await validate(self.model, given, *rules, request=request)
        values = {item.name: _refuse_none(item, _value_of(item, checked)) for item in touched}
        for item in others:
            # The app's own form can change a field that nobody touched, such as a slug.
            value = _value_of(item, checked)
            is_kept = item.is_fixed or (value is None and not item.nullable)
            if not is_kept and value != getattr(record, item.name):
                values[item.name] = value
        return values

    def marks(self, record: object) -> dict[str, str]:
        """Return a short mark of each value that the page shows, to tell later what was touched."""
        return {i.name: i.mark(i.text(getattr(record, i.name))) for i in self.inputs}


def _read_all(inputs: Iterable[Input], texts: Mapping[str, str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    for item in inputs:
        try:
            value = item.read(texts.get(item.name, ""))
        except (ValueError, OverflowError):
            errors[item.name] = [_("This value can't be read.")]
        else:
            if value is not _LEAVE_OUT:
                values[item.name] = value
    if errors:
        raise ValidationError(errors)
    return values


def _with_plain_lines(text: str) -> str:
    """Undo what browsers make of a line break, which they send as two characters."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _value_of(item: Input, checked: BaseModel) -> Any:  # noqa: ANN401
    if item.kind == "json":  # the app's own form can have models inside
        return checked.model_dump(mode="json", include={item.attribute})[item.attribute]
    return getattr(checked, item.attribute)


def _refuse_none(item: Input, value: Any) -> Any:  # noqa: ANN401
    if value is None and not item.nullable:
        raise ValidationError({item.name: [_("This field can't be empty.")]})
    return value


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
        form = _own_form(model, own, known, creating=creating)
    asked = {item.name for item in form.inputs}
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
    for field in fields:
        column = _column(model, field.name)
        if column is None or not _is_for_people(model, field.name, column, creating=creating):
            continue
        if (described := _describe(field)) is None:
            continue
        kind, annotation, choices = described
        default, blank = _default(column), None
        if not column.nullable and default == "":
            blank = ""  # such a column is never NULL, but can be empty
        elif not column.nullable and creating and _has_default(model, field.name, column):
            blank = _LEAVE_OUT
        item = Input(
            field=field,
            kind=kind,
            attribute=f"value_{field.name}",  # a plain name could be one of Pydantic's own
            required=not column.nullable and blank is None,
            nullable=bool(column.nullable),
            choices=choices,
            default=default,
            blank=blank,
            convert=_converter(field),
            has_default=_has_default(model, field.name, column),
        )
        inputs.append(item)
        accepted = annotation | None if column.nullable else annotation
        types[item.attribute] = (accepted, Limits(alias=field.name, default=None))
    labels = {item.name: item.field.label for item in inputs}
    base = type("Labelled", (BaseModel,), {"labels": classmethod(lambda _cls: labels)})
    made = create_model(f"{model.__name__}Form", __base__=base, **types)
    return Form(made, tuple(inputs), is_own=False)


def _own_form(
    model: type[Any], own: type[BaseModel], known: Mapping[str, Field], *, creating: bool
) -> Form:
    if hasattr(own, "authorize"):
        raise ValueError(f"The panel doesn't ask {own.__name__}.authorize(): use can_edit=.")
    inputs = []
    for name, info in own.model_fields.items():
        column = _column(model, name) if name in known else None
        if column is None:
            raise ValueError(f"{own.__name__}.{name} is not a column of {model.__name__} to show.")
        if info.validation_alias not in (None, name):
            raise ValueError(f"{own.__name__}.{name} has an alias. Forms of the panel use names.")
        kind, _annotation, choices = _describe(known[name]) or ("text", Any, {})
        item = Input(
            field=known[name],
            kind=kind,
            attribute=name,
            required=info.is_required(),
            nullable=bool(column.nullable),
            choices=choices,
            default=_default(column) if info.default is PydanticUndefined else info.default,
            blank=None if info.is_required() else _LEAVE_OUT,
            convert=_converter(known[name]),
            has_default=_has_default(model, name, column),
            is_fixed=column.primary_key and not creating,
        )
        inputs.append(item)
    return Form(own, tuple(inputs), is_own=True)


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


def _has_default(model: type[Any], name: str, column: sa.Column[Any]) -> bool:
    """Return whether a new record can be made without a value for the column."""
    if _parameters(model) is not None:
        return name not in _needed(model)
    return column.default is not None or column.server_default is not None


def _default(column: sa.Column[Any]) -> Any:  # noqa: ANN401 - whatever a column holds
    default = column.default
    return default.arg if isinstance(default, sa.ColumnDefault) and default.is_scalar else None


def _describe(field: Field) -> tuple[str, Any, Mapping[str, Any]] | None:
    """Return how to ask for a value, what Pydantic accepts, and the choices, if any.

    None is for a type that the form has no field for, such as a file in the database.
    """
    kind = field.column.type if isinstance(field.column.type, Numeric) else plain_type(field.column)
    if isinstance(kind, sa.JSON):
        return "json", Any, {}
    if isinstance(kind, sa.Enum) and not kind.enum_class:
        names = {name: name for name in kind.enums}
        return "choice", Annotated[str, AfterValidator(partial(_one_of, tuple(names)))], names
    try:
        python = field.column.type.python_type
    except NotImplementedError:
        return None
    if issubclass(python, Enum):
        return "choice", python, {str(member.value): member for member in python}
    if python is bool:
        return "choice", bool, {"true": True, "false": False}
    if python is str:
        return "text", Annotated[str, Limits(max_length=kind.length)], {}
    if python is int:
        small, big = isinstance(kind, sa.SmallInteger), isinstance(kind, sa.BigInteger)
        limit = 2 ** (15 if small else 63 if big else 31)
        return "number", Annotated[int, Limits(ge=-limit, le=limit - 1)], {}
    if python is Decimal:
        # A plain ``Mapped[Decimal]`` doesn't say how many digits the table has.
        digits = Limits(max_digits=kind.precision, decimal_places=kind.scale)
        return "decimal", Annotated[Decimal, digits], {}
    simple: dict[type[Any], tuple[str, Any]] = {
        float: ("decimal", Annotated[float, Limits(allow_inf_nan=False)]),
        datetime: ("datetime-local", datetime),
        date: ("date", date),
        time: ("time", time),
        UUID: ("line", UUID),
    }
    return (*simple[python], {}) if python in simple else None


def _converter(field: Field) -> Callable[[str], Any]:
    """Return what makes a text into the type of the column."""
    converters: dict[type[Any], Callable[[str], Any]] = {
        int: int,
        float: float,
        Decimal: Decimal,
        date: date.fromisoformat,
        time: time.fromisoformat,
        UUID: UUID,
    }
    try:
        return converters.get(field.column.type.python_type, str)
    except NotImplementedError:
        return str


def _one_of(choices: tuple[str, ...], value: str) -> str:
    if value not in choices:
        raise PydanticKnownError("enum", {"expected": ", ".join(map(repr, choices))})
    return value
