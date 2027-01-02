"""The ``name:type`` fields of ``make:model`` and ``make:migration``, such as ``title:string``."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass
from keyword import kwlist
from pathlib import Path

from karu.scaffold._make_base import module_defining

__all__ = [
    "FIELD_HELP",
    "MODEL_NAMES",
    "TABLE_NAMES",
    "Field",
    "Target",
    "find_target",
    "guess_fields",
    "import_lines",
    "model_folders",
    "parse_fields",
]

_FIELD_RE = re.compile(r"([a-z][a-z0-9_]*)(?::([A-Za-z][A-Za-z0-9_]*))?(?::([a-z0-9_,]+))?(\?)?")
_ENUM_VALUE_RE = re.compile(r"[a-z][a-z0-9_]*")
TABLE_NAMES = frozenset({"id", "created_at", "updated_at"})
# Fields can't have these names: the base class or the body of the class uses them.
MODEL_NAMES = frozenset(
    {*TABLE_NAMES, *kwlist, "metadata", "registry", "mapped_column", "relationship"}
    | {"bool", "date", "datetime", "float", "int", "str", "time"}
)


@dataclass(frozen=True, slots=True)
class _Kind:
    """How one type is written in a migration, a model and a factory."""

    column: str
    python: str
    fake: str
    imports: tuple[str, ...] = ()  # for the annotation
    fake_imports: tuple[str, ...] = ()
    column_type: str = ""  # what the model's column has to say beyond the annotation


_DECIMAL = "from decimal import Decimal"
_NOW, _TODAY = "from karu.dates import now", "from karu.dates import today"
_TIME, _LATER = "from datetime import time", "from datetime import timedelta"
# Names of the end of a period, so that a factory's row doesn't end when it starts.
_END_RE = re.compile(r"(^|_)(end|ends|close|closes|finish|finishes)(_|$)")
_KINDS = {
    "string": _Kind(
        'string("{name}", {length})',
        "str",
        "fake.sentence(nb_words=3)",
        column_type="String({length})",
    ),
    "text": _Kind('text("{name}")', "str", "fake.paragraph()"),
    "int": _Kind('integer("{name}")', "int", "fake.random_int(1, 100)"),
    "bigint": _Kind('big_integer("{name}")', "int", "fake.random_int()"),
    "float": _Kind('float_("{name}")', "float", "1.5"),
    "bool": _Kind('boolean("{name}")', "bool", "False"),
    "decimal": _Kind(
        'decimal("{name}", 10, 2)',
        "Decimal",
        'Decimal("9.99")',
        (_DECIMAL,),
        (_DECIMAL,),
        column_type="orm.Numeric(10, 2)",
    ),
    "date": _Kind('date("{name}")', "date", "today()", ("from datetime import date",), (_TODAY,)),
    "time": _Kind('time("{name}")', "time", "time(9, 0)", (_TIME,), (_TIME,)),
    "enum": _Kind('string("{name}", {length})', "", ""),
    "datetime": _Kind(
        'timestamp_tz("{name}")', "datetime", "now()", ("from datetime import datetime",), (_NOW,)
    ),
    "json": _Kind(
        'json("{name}")',
        "dict[str, Any]",
        "{}",
        ("from typing import Any",),
        column_type="orm.Json",
    ),
    "encrypted": _Kind(
        'text("{name}")',
        "Encrypted[str]",
        "Encrypted(fake.password())",
        ("from karu.crypt import Encrypted",),
        ("from karu.crypt import Encrypted",),
        column_type="orm.EncryptedText(Encrypted)",
    ),
}
_KEYS = {
    "Uuid7Key": _Kind('uuid("{name}")', "UUID", "", ("from uuid import UUID",)),
    "UlidKey": _Kind('ulid("{name}")', "str", ""),
    "": _Kind('foreign_id("{name}")', "int", ""),
}
FIELD_HELP = (
    f"Fields as name:type, where the type is {', '.join(_KINDS)}, or a model, as in "
    "author:User. An enum names its values, as in status:enum:draft,paid. End with ? when it may "
    "be empty."
)
_FAKE_BY_NAME = {
    "currency": "fake.currency_code()",
    "email": "fake.email()",
    "slug": "fake.slug()",
}
_BIRTH_DATES = frozenset({"birth_date", "birthday", "date_of_birth", "dob"})
# Models whose ``name`` is a person's. Another model's is a word or two, such as a ticket type's.
_PEOPLE = (
    "User",
    "Customer",
    "Person",
    "Author",
    "Member",
    "Contact",
    "Employee",
    "Client",
    "Student",
    "Patient",
)


def _is_hidden_field(name: str) -> bool:
    """Whether a generated model column holds a password and should be marked ``orm.HIDDEN``."""
    return name in {"password", "password_hash"} or name.endswith(("_password", "_password_hash"))


def _fake_for(name: str, kind: str, model: str) -> tuple[str, tuple[str, ...]] | None:
    """A value that suits the field's name, with what it imports, or ``None`` for the usual one."""
    if kind == "string":
        if name == "name":
            person = model.endswith(_PEOPLE)
            return "fake.name()" if person else 'fake.sentence(nb_words=2).rstrip(".")', ()
        if name in _FAKE_BY_NAME:
            return _FAKE_BY_NAME[name], ()
        if name.endswith("_email"):
            return "fake.email()", ()
        if name == "status" or name.endswith("_status"):
            return '"draft"', ()
        if name.endswith("_id"):  # a number of someone else's, such as a national_id
            return 'fake.numerify("########")', ()
    if kind == "date" and name in _BIRTH_DATES:
        return "fake.date_of_birth()", ()
    if kind == "int" and name in {"weekday", "day_of_week"}:
        return "fake.random_int(0, 6)", ()
    if _END_RE.search(name):
        if kind == "datetime":
            return "now() + timedelta(hours=1)", (_NOW, _LATER)
        if kind == "date":
            return "today() + timedelta(days=1)", (_TODAY, _LATER)
        if kind == "time":
            return "time(17, 0)", (_TIME,)
    return None


@dataclass(frozen=True, slots=True)
class Target:
    """The model that a relation points to."""

    name: str
    table: str
    key: str = ""  # the class in karu.orm that gives it its id, or empty for a number
    module: str = ""


def model_folders(root: Path) -> list[Path]:
    """Where an app keeps its models: ``app/models`` first, then other ``models`` folders."""
    app = root / "app"
    usual = app / "models"
    return [usual, *sorted(path for path in app.rglob("models") if path != usual)]


def find_target(name: str, folders: Iterable[Path]) -> tuple[Target, Path]:
    """Read a model's table and key from its file, without running it."""
    for folder in folders:
        module = module_defining(folder, name)
        if module is None:
            continue
        tree = ast.parse((folder / f"{module}.py").read_text(encoding="utf-8"))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
        values = {
            ast.unparse(target): node.value
            for node in cls.body
            if isinstance(node, ast.Assign)
            for target in node.targets
        }
        table = values.get("__tablename__")
        named = isinstance(table, ast.Constant) and isinstance(table.value, str)
        bases = {ast.unparse(base).rpartition(".")[2] for base in cls.bases}
        key = next((key for key in ("Uuid7Key", "UlidKey") if key in bases), "")
        id_type = next(
            (
                ast.unparse(node.annotation)
                for node in cls.body
                if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == "id"
            ),
            None,
        )
        if not named or (not key and id_type != "Mapped[int]"):
            raise ValueError(f"Can't read the table and id of {name}: write the relation by hand.")
        return Target(name, str(ast.literal_eval(table)), key, module), folder
    raise ValueError(f"There is no {name} model in app/models. Create it first: make:model {name}")


@dataclass(frozen=True, slots=True)
class Field:
    """One column. ``author:User`` is the column ``author_id`` and the relation ``author``."""

    name: str
    type: str
    nullable: bool = False
    relation: str | None = None
    target: Target | None = None  # what the relation points to
    length: int = 255  # of a string
    unique: bool = False
    hidden: bool = False  # kept out of JSON and logs, as passwords are anyway
    values: tuple[str, ...] = ()  # of an enum
    enum: str = ""  # the name of its class

    @property
    def _kind(self) -> _Kind:
        return _KINDS[self.type] if self.target is None else _KEYS[self.target.key]

    def migration(self) -> str:
        """Its lines in a migration."""
        ending = ".nullable()" if self.nullable else ""
        ending += ".unique()" if self.unique else ""
        if self.target is None:
            return f"    t.{self._kind.column.format(name=self.name, length=self.length)}{ending}\n"
        # A row that others need can't be deleted. They stay when they can do without it.
        on_delete = "set null" if self.nullable else "restrict"
        rule = f'.constrained("{self.target.table}", on_delete="{on_delete}")'
        return _wrapped(f"    t.{self._kind.column.format(name=self.name)}{ending}.index(){rule}")

    def model(self, relation_options: str = "") -> str:
        """Its lines in a model."""
        python = self.enum or self._kind.python
        python = f"{python} | None" if self.nullable else python
        if self.target is not None:
            args = [f'ForeignKey("{self.target.table}.id")']
        else:
            column_type = self._kind.column_type.format(length=self.length)
            args = [column_type] if column_type else []
        secret = self.hidden or _is_hidden_field(self.name)
        if self.target is None and self.type in {"string", "text"} and secret:
            args.append("info=orm.HIDDEN")
        args += ["default=None"] if self.nullable else []
        value = f" = mapped_column({', '.join(args)})" if args else ""
        line = _wrapped(f"    {self.name}: Mapped[{python}]{value}")
        if self.relation is None:
            return line
        related = f"{self.type} | None" if self.nullable else self.type
        call = f"relationship({relation_options}init=False)"
        return line + _wrapped(f"    {self.relation}: Mapped[{related}] = {call}")

    def enum_class(self) -> str:
        """The class of its values, which goes above the model. Empty for another type."""
        if not self.enum:
            return ""
        members = "".join(f'    {value.upper()} = "{value}"\n' for value in self.values)
        about = f'    """What ``{self.name}`` can be."""'
        return f"class {self.enum}(StrEnum):\n{about}\n\n{members}\n\n"

    def factory(self, model: str) -> str | None:
        """Its entry in a factory. The caller gives what a relation points to."""
        value = self._fake(model)
        return None if value is None else f'"{self.name}": {value[0]}'

    def imports(self) -> tuple[str, ...]:
        return ("from enum import StrEnum",) if self.enum else self._kind.imports

    def factory_imports(self) -> tuple[str, ...]:
        value = self._fake("")  # no value for a name needs an import
        return () if value is None else value[1]

    def _fake(self, model: str) -> tuple[str, tuple[str, ...]] | None:
        """The factory's value and what it imports. ``None`` when the factory leaves it out."""
        if self.relation is not None or self.nullable:
            return None
        if self.enum:
            return f"{self.enum}.{self.values[0].upper()}", ()
        return _fake_for(self.name, self.type, model) or (self._kind.fake, self._kind.fake_imports)


def _wrapped(line: str) -> str:
    """The line, with the arguments of its last call on their own line when it is too long."""
    if len(line) <= 100 or not line.endswith(")"):
        return f"{line}\n"
    depth = 0
    for at in range(len(line) - 1, 0, -1):
        depth += {")": 1, "(": -1}.get(line[at], 0)
        if depth == 0:
            return f"{line[: at + 1]}\n        {line[at + 1 : -1]}\n    )\n"
    return f"{line}\n"


def parse_fields(
    raw: Iterable[str],
    find: Callable[[str], Target],
    *,
    taken: Container[str] = (),
    own: str = "",
) -> list[Field]:
    """The fields of a command line. Raises ``ValueError`` that says which one is wrong.

    ``find`` looks up the model of a relation. ``taken`` has names that are used already. ``own``
    is the model being made: its ``<own>_id`` is no relation, as no first row could be saved.
    """
    fields: list[Field] = []
    for text in raw:
        match = _FIELD_RE.fullmatch(text)
        if match is None:
            raise ValueError(f"Invalid field {text!r}: write name:type, e.g. title:string.")
        name, kind, optional = match[1], match[2] or _guess(match[1]), match[4] is not None
        values = _enum_values(text, kind, match[3])
        if match[2] is None:
            model = _model_of(name, find, taken)
            kind = model if model and model != own else kind
        relation = name.removesuffix("_id") if kind[0].isupper() else None
        if relation is None and kind not in _KINDS:
            raise ValueError(f"Unknown type {kind!r} of {name}: use {', '.join(_KINDS)}.")
        names = (f"{relation}_id", relation) if relation else (name,)
        for used in names:
            if used in taken:
                raise ValueError(_reserved_field_error(text, used))
            if any(used in (field.name, field.relation) for field in fields):
                raise ValueError(f"The field {used!r} is there twice.")
        target = find(kind) if relation else None
        enum = own + "".join(part.capitalize() for part in name.split("_")) if values else ""
        field = Field(names[0], kind, optional, relation, target, values=values, enum=enum)
        fields.append(field)
    named = [f.enum for f in fields if f.enum]
    taken_names = {f.type for f in fields if f.target}
    if clash := {name for name in named if name in taken_names or named.count(name) > 1}:
        raise ValueError(f"Two classes would be called {min(clash)}: rename a field.")
    return fields


def _reserved_field_error(text: str, used: str) -> str:
    if used in ("metadata", "registry"):
        hint = " such as 'meta'" if used == "metadata" else ""
        return (
            f"Invalid field {text!r}: {used!r} is reserved by SQLAlchemy DeclarativeBase; "
            f"pick another column name{hint}."
        )
    return f"Invalid field {text!r}: {used!r} already means something else."


def _enum_values(text: str, kind: str, listed: str | None) -> tuple[str, ...]:
    """The values of an ``enum`` field, as listed after its type."""
    if kind != "enum":
        if listed is not None:
            raise ValueError(
                f"Invalid field {text!r}: only an enum lists values. Set a length, precision "
                "or unique in the migration."
            )
        return ()
    values = tuple(listed.split(",")) if listed else ()
    if (
        not values
        or len(set(values)) != len(values)
        or not all(_ENUM_VALUE_RE.fullmatch(value) and len(value) <= 255 for value in values)
    ):
        raise ValueError(
            f"Invalid field {text!r}: list its values, each once and starting with a letter, "
            "e.g. status:enum:draft,paid."
        )
    return values


def guess_fields(names: Iterable[str], find: Callable[[str], Target] | None = None) -> list[Field]:
    """Added columns of which only the names are known. ``find`` is as in ``parse_fields``."""
    fields: dict[str, Field] = {}
    for name in names:
        if re.fullmatch(r"[a-z][a-z0-9_]*", name) is None:
            raise ValueError(f"Invalid column {name!r}: start it with a letter.")
        model = None if find is None else _model_of(name, find)
        if find is not None and model is not None:
            fields[name] = Field(name, model, False, name.removesuffix("_id"), find(model))
        else:
            fields[name] = Field(name, _guess(name))
    return list(fields.values())


def _model_of(name: str, find: Callable[[str], Target], taken: Container[str] = ()) -> str | None:
    """The model that a column such as ``user_id`` points to, if the app has it."""
    if not name.endswith("_id") or name.removesuffix("_id") in taken:
        return None
    model = "".join(part.capitalize() for part in name.removesuffix("_id").split("_"))
    try:
        find(model)
    except ValueError:  # no such model, or one whose key can't be read
        return None
    return model


def _guess(name: str) -> str:
    """The type of a field without one, from the usual endings."""
    if name in _BIRTH_DATES:
        return "date"
    if name in {"parent_id", "owner_id"} or name.endswith("_by_id"):
        return "bigint"  # a row of this app, under another name
    if name.endswith("_id"):
        return "string"  # no such model: a number of someone else's, whose leading zeros count
    if name.endswith("_at"):
        return "datetime"
    if name.endswith(("_on", "_date")):
        return "date"
    if name.startswith(("is_", "has_")):
        return "bool"
    if name.endswith("_count"):
        return "int"
    return "string"


def import_lines(lines: Iterable[str]) -> str:
    """``from module import name`` statements, sorted and with one for each module."""
    names: dict[str, set[str]] = {}
    for line in lines:
        module, _, name = line.removeprefix("from ").partition(" import ")
        names.setdefault(module, set()).add(name)
    return "".join(
        f"from {module} import {', '.join(sorted(found))}\n"
        for module, found in sorted(names.items())
    )
