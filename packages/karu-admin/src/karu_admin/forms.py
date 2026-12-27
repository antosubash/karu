"""The form that creates or changes a record, made from the columns of its model."""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from functools import partial
from math import isfinite
from typing import Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from karu import jsonlib
from karu.dates import from_wall_time, local
from karu.i18n import gettext as _
from karu.orm import Json, Numeric
from karu.validation import FieldRule, UploadedFile, ValidationError, validate
from karu.validation import field as rule_on
from karu.web import Request
from pydantic import AfterValidator, BaseModel, create_model
from pydantic import Field as Limits
from pydantic_core import PydanticKnownError
from sqlalchemy.orm.base import LoaderCallableStatus

from karu_admin.fields import Field, plain_type
from karu_admin.uploads import Upload

__all__ = ["Form", "Input", "form_of", "is_taken", "remove_box"]


_LEAVE_OUT = object()
_HOOKS = {"authorize", "labels", "messages", "rules"}
"""What Karu's validation calls on a model."""
_FIXED = (str, int, float, Decimal, date, time, UUID, Enum)
_EMPTY = "(empty)"
"""Stands for a choice that is an empty text, which would mean that nothing was chosen."""


class _SkippedTimeError(ValueError):
    """A time that the clocks of the app's zone skip when they go forward."""

    def __init__(self, value: datetime) -> None:
        super().__init__(value)
        self.value = value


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
    choice_labels: Mapping[str, str] = dataclass_field(default_factory=dict[str, str])
    default: Any = None
    """What a new record gets if the field is left empty, where that is known."""

    blank: Any = None
    """What an empty field means. ``_LEAVE_OUT`` is for a field that then gets its default."""

    upload: Upload | None = None
    """Where the file goes, if the field takes one."""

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
        if self.kind == "choice":  # an old value that is no choice any more can't be shown
            return next(
                (
                    key
                    for key, choice in self.choices.items()
                    if isinstance(choice, bool) is isinstance(value, bool) and choice == value
                ),
                "",
            )
        match value:
            case datetime():
                try:
                    moment = local(value)
                except OverflowError:  # not in the years 1 to 9999 there
                    return ""
                return moment.replace(tzinfo=None).isoformat(timespec="seconds")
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
            value = jsonlib.loads(text)
            return self.blank if value is None else value
        if self.kind == "datetime-local":
            return self._moment(datetime.fromisoformat(text))
        return self.choices.get(text, text)

    def mark(self, text: str) -> str:
        """Return the same mark for a text and for what comes back if nobody touches it."""
        plain = _with_plain_lines(text).strip()
        if self.kind in ("time", "datetime-local") and plain.count(":") == 2:
            plain = plain.removesuffix(":00")  # as browsers do
        if self.kind == "decimal" and "." in plain and "e" not in plain.lower():
            plain = plain.rstrip("0").rstrip(".")  # 1.50 is 1.5
        return hashlib.sha256(plain.encode(errors="replace")).hexdigest()[:16]

    def _moment(self, value: datetime) -> datetime:
        """Read a time without a zone as the page shows it, in the time zone of the app."""
        try:
            moment = from_wall_time(value).astimezone(UTC)
        except ValueError:
            raise _SkippedTimeError(value) from None
        kind = plain_type(self.field.column)
        return (
            moment
            if isinstance(kind, sa.DateTime) and kind.timezone
            else moment.replace(tzinfo=None)
        )


@dataclass(frozen=True, slots=True)
class Form:
    """What a browser may send, and how the page asks for it."""

    model: type[BaseModel]
    inputs: tuple[Input, ...]

    @property
    def uploads(self) -> dict[str, Upload]:
        """Return where the files of this form go, by the name of their column."""
        return {item.name: item.upload for item in self.inputs if item.upload}

    async def read_new(
        self, request: Request, sent: Mapping[str, str], *rules: FieldRule
    ) -> dict[str, Any]:
        """Validate a new record, and return its values by the name of their column.

        A field that was left empty is not among them if the model has a default for it.
        """
        return await self._read(request, self.inputs, sent, rules)

    async def read_changes(
        self,
        request: Request,
        sent: Mapping[str, str],
        shown: Mapping[str, str],
        record: object,
        *rules: FieldRule,
    ) -> dict[str, Any]:
        """Validate the fields that someone changed, and return their values.

        ``shown`` is what ``marks()`` returned for the page. A field that nobody touched is neither
        checked nor saved: its value can be older than the form's rules, or someone else can have
        changed it since. The same goes for one that has the new value already, such as after a
        second click on the button.
        """
        current = self.marks(record)
        touched = []
        for item in self.inputs:
            if item.upload:  # a new file, or a tick in the box that removes the old one
                removed = remove_box(item.name) in sent and not item.required
                changed = await request.file(item.name) is not None or (
                    removed and getattr(record, item.name) not in (None, "")
                )
            else:
                changed = item.name in sent and item.mark(sent[item.name]) not in (
                    shown.get(item.name),
                    current[item.name],
                )
            if changed:
                touched.append(item)
        return await self._read(request, touched, sent, rules)

    async def read_one(self, request: Request, name: str, text: str) -> Any:  # noqa: ANN401
        """Return the value of one field, or None if it is empty or wrong."""
        asked = [item for item in self.inputs if item.name == name]
        if "\x00" in text:
            return None
        try:
            return (await self._read(request, asked, {name: text}, ())).get(name)
        except ValidationError:
            return None

    async def _read(
        self,
        request: Request,
        inputs: Iterable[Input],
        sent: Mapping[str, str],
        rules: Iterable[FieldRule],
    ) -> dict[str, Any]:
        given: dict[str, Any] = {}
        blanks: dict[str, Any] = {}  # fields without a file, which Pydantic doesn't check
        errors: dict[str, list[str]] = {}
        rules = list(rules)
        for item in inputs:
            if item.upload:  # a text that was sent for it is never taken as a path
                if (file := await request.file(item.name)) is not None:
                    given[item.name] = file
                    if item.upload.rule:
                        rules.append(rule_on(item.name, item.upload.rule))
                elif item.required:
                    errors[item.name] = [_("Choose a file.")]
                elif item.blank is not _LEAVE_OUT:
                    blanks[item.name] = item.blank
                continue
            try:
                value = item.read(sent.get(item.name, ""))
            except _SkippedTimeError as skipped:
                errors[item.name] = [
                    _(
                        "{time} does not exist on {date}, because the clocks go forward.",
                        time=f"{skipped.value:%H:%M}",
                        date=skipped.value.date().isoformat(),
                    )
                ]
            except (ValueError, OverflowError):
                errors[item.name] = [_("This value can't be read.")]
            else:
                if value is not _LEAVE_OUT:
                    given[item.name] = value
        if errors:
            raise ValidationError(errors)
        asked = [rule for rule in rules if rule.name.split(".")[0] in given]
        checked = await validate(self.model, given, *asked, request=request)
        values = {i.name: getattr(checked, i.attribute) for i in self.inputs if i.name in given}
        needed = {item.name for item in self.inputs if not item.nullable}
        if empty := [name for name, value in values.items() if value is None and name in needed]:
            raise ValidationError({name: [_("This field can't be empty.")] for name in empty})
        return values | blanks

    def marks(self, record: object) -> dict[str, str]:
        """Return a short mark of each value that the page shows, to tell later what was touched."""
        return {
            i.name: i.mark(i.text(getattr(record, i.name))) for i in self.inputs if not i.upload
        }


def remove_box(name: str) -> str:
    """Return the name of the box that removes the file of a field."""
    return f"_remove-{name}"


def _with_plain_lines(text: str) -> str:
    """Undo what browsers make of a line break, which they send as two characters."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def form_of(
    model: type[Any],
    fields: Iterable[Field],
    *,
    creating: bool,
    uploads: Mapping[str, Upload] | None = None,
    tenant: str | None = None,
) -> Form:
    """Return the form for what the constructor of a model takes.

    The constructor of an ``orm.Model`` leaves out what the app or the database fills in, such as
    ``id`` and ``created_at``. If it needs what the form can't ask for, this is a ``ValueError``.

    A new record also needs its ``tenant``, whether or not the constructor takes that. It can't
    change later, because the records that belong to this one would stay behind.
    """
    inputs: list[Input] = []
    types: dict[str, Any] = {}
    fields = list(fields)
    names = {field.name for field in fields}
    for field in fields:
        column = _column(model, field.name)
        if column is None:
            continue
        is_tenant = field.name == tenant
        if is_tenant:
            asked = creating and not _fills_tenant(model, field.name, column)
        else:
            asked = _is_for_people(model, field.name, column, creating=creating)
        if not asked:
            continue
        upload = (uploads or {}).get(field.name)
        described = ("file", UploadedFile, {}) if upload else _describe(field)
        if described is None:
            continue
        kind, annotation, choices = described
        choice_labels = {} if upload else {_choice_key(v): label for v, label in field.choices}
        nullable = bool(column.nullable) and not is_tenant
        default = None if is_tenant else _default(model, field.name, column)
        # A NOT NULL column with this default can be empty, but is never NULL.
        blank = "" if default == "" and not nullable else None
        if creating and not is_tenant and _has_default(model, field.name, column):
            blank = _LEAVE_OUT
        item = Input(
            field=field,
            kind=kind,
            attribute=_attribute(field.name, names),
            required=not nullable and blank is None,
            nullable=nullable,
            choices=choices,
            choice_labels=choice_labels,
            default=default,
            blank=blank,
            upload=upload,
        )
        inputs.append(item)
        accepted = annotation | None if nullable else annotation
        types[item.attribute] = (accepted, Limits(alias=field.name, default=None))
    labels = {item.name: item.field.label for item in inputs}

    def translate(_cls: type[BaseModel]) -> dict[str, str]:
        return {name: _(label) for name, label in labels.items()}

    base = type("Labelled", (BaseModel,), {"labels": classmethod(translate)})
    made = create_model(f"{model.__name__}Form", __base__=base, **types)
    if creating and (missing := sorted(_needed(model) - labels.keys())):
        raise ValueError(
            f"The panel can't create a {model.__name__}: its constructor needs {missing[0]!r}, "
            "which the form doesn't have."
        )
    if creating and tenant is not None and tenant not in labels:
        column = _column(model, tenant)
        if column is None or not _fills_tenant(model, tenant, column):
            raise ValueError(
                f"The panel can't create a {model.__name__}: it has no field that asks for "
                f"{tenant!r}. Leave can_create= out."
            )
    return Form(made, tuple(inputs))


def _attribute(name: str, names: set[str]) -> str:
    """Return the field's own name, for the app's rules, unless Pydantic or Karu uses it."""
    if not (name.startswith("_") or name in _HOOKS or hasattr(BaseModel, name)):
        return name
    other = f"value_{name}"
    while other in names:
        other += "_"
    return other


def _column(model: type[Any], name: str) -> sa.Column[Any] | None:
    """Return the column of an attribute, or None if the database works it out."""
    column = sa.inspect(model).column_attrs[name].columns[0]
    return column if isinstance(column, sa.Column) and column.computed is None else None


def _is_for_people(model: type[Any], name: str, column: sa.Column[Any], *, creating: bool) -> bool:
    """Return whether a person fills in the column, and not the app or the database."""
    mapper = sa.inspect(model)
    if column is mapper.polymorphic_on or (column.primary_key and not creating):
        return False
    if (parameters := _parameters(model)) is not None:
        return name in parameters and (not column.primary_key or name in _needed(model))
    # A constructor that takes everything doesn't tell.
    if column.primary_key:
        return not _fills_key(model, name)
    filled = column.default is not None or column.server_default is not None
    return not (column.onupdate is not None or (filled and isinstance(column.type, sa.DateTime)))


def _fills_key(model: type[Any], name: str) -> bool:
    """Return whether the app or the database chooses the primary key of a new record."""
    # With a table for each subclass, the key is a column of each, and the first table fills it.
    first = sa.inspect(model).column_attrs[name].columns[-1]
    filled = first.default is not None or first.server_default is not None
    return filled or first is first.table.autoincrement_column


def _fills_tenant(model: type[Any], name: str, column: sa.Column[Any]) -> bool:
    """Return whether a new record is a tenant itself, with a key that nobody has to choose."""
    if not column.primary_key:
        return False
    if name in (_parameters(model) or {}):
        return name not in _needed(model)
    return _fills_key(model, name)


def _parameters(model: type[Any]) -> Mapping[str, inspect.Parameter] | None:
    """Return what the constructor takes, or None if it takes everything."""
    parameters = inspect.signature(model).parameters
    return None if any(p.kind is p.VAR_KEYWORD for p in parameters.values()) else parameters


def is_taken(model: type[Any], name: str) -> bool:
    """Return whether the constructor takes a value for the column."""
    parameters = _parameters(model)
    return parameters is None or name in parameters


def _needed(model: type[Any]) -> set[str]:
    """Return what the constructor can't do without."""
    return {name for name, p in (_parameters(model) or {}).items() if p.default is p.empty}


def _has_default(model: type[Any], name: str, column: sa.Column[Any]) -> bool:
    """Return whether a new record gets a value for the column if nobody gives one, or NULL."""
    if _parameters(model) is not None:
        return name not in _needed(model)
    return column.nullable or column.default is not None or column.server_default is not None


def _default(model: type[Any], name: str, column: sa.Column[Any]) -> Any:  # noqa: ANN401
    """Return the value that a new record gets if nobody gives one, or None if that isn't fixed."""
    if (parameters := _parameters(model)) is not None:
        given = parameters[name].default
        if given is not LoaderCallableStatus.DONT_SET:  # which leaves it to the column
            return given if isinstance(given, _FIXED) else None
    default = column.default
    return default.arg if isinstance(default, sa.ColumnDefault) and default.is_scalar else None


def _choice_key(value: Any) -> str:  # noqa: ANN401 - whatever a column holds
    if isinstance(value, Enum):
        return value.name
    if value == "":
        return _EMPTY
    return str(value)


def _describe(field: Field) -> tuple[str, Any, Mapping[str, Any]] | None:
    """Return how to ask for a value, what Pydantic accepts, and the choices, if any.

    None is for a type that the form has no field for, such as a file in the database.
    """
    own = field.column.type
    kind = own if isinstance(own, Numeric) else plain_type(field.column)
    if field.choices:
        try:
            python: Any = own.python_type
        except NotImplementedError:
            python = Any
        values = tuple(value for value, _label in field.choices)
        mapping = {_choice_key(value): value for value, _label in field.choices}
        allowed = AfterValidator(partial(_one_of, values))
        return "choice", Annotated[python, allowed], mapping
    if isinstance(own, Json) or (isinstance(own, sa.JSON) and own.none_as_null):
        # The others store None as JSON's null, or take objects of the app.
        return "json", Any, {}
    if isinstance(own, sa.Enum) and not own.enum_class:
        names = {name or _EMPTY: name for name in own.enums}
        allowed = AfterValidator(partial(_one_of, tuple(own.enums)))
        return "choice", Annotated[str, allowed], names
    try:
        python = own.python_type
    except NotImplementedError:
        return None
    if issubclass(python, Enum):
        return "choice", python, {member.name: member for member in python}
    if python is bool:
        return "choice", bool, {"true": True, "false": False}
    if python is str:
        length = kind.length if isinstance(kind, sa.String) else None
        return "text", Annotated[str, Limits(max_length=length)], {}
    if python is int:
        small, big = isinstance(kind, sa.SmallInteger), isinstance(kind, sa.BigInteger)
        limit = 2 ** (15 if small else 63 if big else 31)
        return "number", Annotated[int, Limits(ge=-limit, le=limit - 1)], {}
    if python is Decimal:
        # A plain ``Mapped[Decimal]`` doesn't say how many digits the table has.
        if isinstance(kind, Numeric | sa.Numeric):
            digits = Limits(max_digits=kind.precision, decimal_places=kind.scale)
        else:
            digits = Limits()
        return "decimal", Annotated[Decimal, digits], {}
    if python is time and isinstance(kind, sa.Time) and kind.timezone:
        return None  # browsers have no field for a time of day with a zone
    simple: dict[type[Any], tuple[str, Any]] = {
        float: ("decimal", Annotated[float, Limits(allow_inf_nan=False)]),
        datetime: ("datetime-local", datetime),
        date: ("date", date),
        time: ("time", time),
        UUID: ("line", UUID),
    }
    return (*simple[python], {}) if python in simple else None


def _one_of(choices: tuple[Any, ...], value: Any) -> Any:  # noqa: ANN401 - validated value
    if value not in choices:
        raise PydanticKnownError("enum", {"expected": ", ".join(map(repr, choices))})
    return value
