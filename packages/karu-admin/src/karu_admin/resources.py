"""Which of the app's models the panel shows, and which of their fields."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field, replace
from enum import Enum
from itertools import combinations
from typing import Any

import sqlalchemy as sa
from karu.auth import Ability
from karu.log import is_secret_key
from karu.orm import SoftDeletes, hidden_fields
from karu.storage import StorageError, normalize_storage_path
from karu.strings import snake
from karu.validation import Exists, FieldRule, Unique
from sqlalchemy.exc import NoReferencedTableError
from sqlalchemy.orm import ColumnProperty, InstrumentedAttribute, Mapper

from karu_admin.fields import Field, plain_type
from karu_admin.forms import Form, form_of
from karu_admin.inheritance import KeysOfParents
from karu_admin.rules import Rule, ability, anyone, no_one
from karu_admin.tenant_names import TenantName, tenant_name_of
from karu_admin.tenants import InTenant, owned_target, reads_tenants, tenant_of, why_unchecked
from karu_admin.uploads import Upload

__all__ = ["Resource", "Section", "sections_of"]

type ChoiceSpec = Sequence[tuple[Any, str]] | Mapping[Any, str] | type[Enum]

_LIST_LENGTH = 6
_TITLES = ("name", "title", "label")
_FILE_NAME = 40
"""The room that the name of a stored file can take: random letters and an extension."""
# Besides the names that Karu's log leaves out: they stand for a secret in another form.
_SECRET_WORDS = frozenset(
    {
        "digest",
        "hash",
        "jwt",
        "mnemonic",
        "otp",
        "passcode",
        "pin",
        "pwd",
        "recovery",
        "salt",
        "totp",
    }
)
# A "key" or "code" alone says nothing, as in ``postal_code``, so these count as a whole.
_SECRET_NAMES = (
    *("encryption_key", "master_key", "signing_key"),
    *("auth_code", "backup_code", "login_code", "mfa_code", "reset_code", "security_code"),
    *("two_factor_code", "two_factor_key", "two_factor_seed", "verification_code"),
    "seed_phrase",
)
_SECRET_PARTS = ("passphrase", "passwd", "password", "secret")


@dataclass(frozen=True, slots=True)
class Resource[M]:
    """A model that the panel shows: ``AdminPackage(resources=(Resource(Post),))``.

    Hidden and encrypted fields are never shown. A field with a name like ``password_hash`` or
    ``api_token`` that isn't marked as hidden is left out too, unless ``columns`` lists it.
    """

    model: type[M]
    _: KW_ONLY

    name: str = ""
    """The model's name in addresses. By default its table's, such as ``blog-posts``."""

    label: str = ""
    """The heading of the list. Mark it with ``gettext_noop()`` to translate it."""

    singular: str = ""
    """What one record is called, as in "New post". By default the model's class name."""

    title: InstrumentedAttribute[Any] | None = None
    """The column that names a record, in headings, lists and where others refer to it.

    By default ``name``, ``title`` or ``label``, if the panel shows one of them.
    """

    columns: Sequence[InstrumentedAttribute[Any]] = ()
    """The columns of the list. By default the first six."""

    search: Sequence[InstrumentedAttribute[Any]] | None = None
    """The text columns that a search looks in. By default all of them; ``()`` for none."""

    labels: Mapping[str, str] = field(default_factory=dict[str, str])
    """What to call the fields, by their name: ``{"body": gettext_noop("Text")}``."""

    fields: Sequence[InstrumentedAttribute[Any]] | None = None
    """What the form asks for. By default all that the model's constructor takes."""

    uploads: Mapping[InstrumentedAttribute[Any], Upload] = field(
        default_factory=dict[InstrumentedAttribute[Any], Upload]
    )
    """Text columns for which the form takes a file, and that then hold its path."""

    choices: Mapping[InstrumentedAttribute[Any] | str, ChoiceSpec] = field(
        default_factory=dict[InstrumentedAttribute[Any] | str, ChoiceSpec]
    )
    """Allowed values and labels: ``{Post.status: (("draft", "Draft"), ("live", "Live"))}``."""

    rules: Sequence[FieldRule] = ()
    """What the app checks in the form, besides types and lengths: ``field("title", MinLen(3))``.

    A rule runs when its field was filled in or changed, and sees only such fields.
    """

    across_tenants: Sequence[InstrumentedAttribute[Any]] = ()
    """Foreign keys that may name a record of any tenant, for a model with ``orm.TenantOwned``.

    It is for a record with another kind of tenant, such as a customer of a company at the desk of
    an office, and for the parent of a tenant. Every other reference has to stay in the tenant.
    """

    can_view: Rule | None = None
    """Who may see the model, out of those who may use the panel. By default all of them.

    A model with ``orm.TenantOwned`` needs it, because the panel shows the rows of every tenant.
    """

    can_create: Rule = no_one
    """Who may add a record."""

    can_edit: Rule = no_one
    """Who may change a record, given the user and the record as it was."""

    can_delete: Rule = no_one
    """Who may delete a record, given the user and the record, and restore it if that's possible.

    Deleted records can then be seen by everyone whom ``can_view`` lets in. The record comes
    without its relations: a rule that needs one can be ``async`` and query it.
    """


@dataclass(frozen=True, slots=True)
class Section:
    """A ``Resource`` that was checked, with everything filled in."""

    name: str
    label: str
    singular: str
    title: Field | None
    """The field that names a record, or None if only its key does."""

    model: type[Any]
    key: InstrumentedAttribute[Any]
    fields: tuple[Field, ...]
    listed: tuple[Field, ...]
    search: tuple[InstrumentedAttribute[Any], ...]
    search_references: bool
    """Whether a search also looks at the titles of what the records refer to."""

    rules: tuple[FieldRule, ...]
    tenant: str | None
    """The attribute that names the tenant of a record, for a model with ``orm.TenantOwned``."""

    across_tenants: frozenset[str]
    """The fields that may refer to a record of any tenant."""

    reads_tenants: bool
    """Whether reading these records takes the rows of every tenant."""

    can_view: Ability[Any]
    can_create: Ability[Any]
    can_edit: Ability[Any]
    can_delete: Ability[Any]
    create_form: Form | None
    """The form for a new record, or None if the app lets nobody add one here."""
    edit_form: Form | None
    deletes: bool
    """Whether the app lets anyone delete records here."""
    restores: bool
    """Whether deleted records can be seen and restored."""

    def sort_field(self, name: str) -> Field | None:
        """Return the listed field with this name, if a list can be sorted by it."""
        return next((f for f in self.listed if f.name == name and f.sortable), None)


def sections_of(
    resources: Iterable[Resource[Any]], tenant_names: Mapping[type[Any], TenantName] | None = None
) -> dict[str, Section]:
    """Check the resources and return them by name. A mistake raises a ``ValueError``."""
    named: dict[str, Resource[Any]] = {}
    for resource in resources:
        name = resource.name or _table(resource.model).name.replace("_", "-")
        if name in named:
            raise ValueError(f"Two resources are called {name!r}: give one another name=.")
        named[name] = resource
    # The first one wins where a table has two sections. A class for some of a table's rows is no
    # place to look for all of them.
    by_table = {
        _table(resource.model): name
        for name, resource in reversed(named.items())
        if not sa.inspect(resource.model).single
    }
    return {
        name: _section(name, resource, by_table, tenant_names or {})
        for name, resource in named.items()
    }


def _table(model: type[Any]) -> sa.Table:
    mapper = sa.inspect(model, raiseerr=False)
    if not isinstance(mapper, Mapper) or not isinstance(mapper.local_table, sa.Table):
        raise ValueError(f"Resource() takes a model class, got {model!r}.")
    return mapper.local_table


def _section(
    name: str,
    resource: Resource[Any],
    by_table: dict[sa.Table, str],
    tenant_names: Mapping[type[Any], TenantName],
) -> Section:
    model, mapper = resource.model, sa.inspect(resource.model)
    hidden, tenant, of_tenants = hidden_fields(model), tenant_of(model), reads_tenants(model)
    if of_tenants and resource.can_view is None:
        raise ValueError(
            f"The panel shows what every tenant has in {model.__name__}, so say who may see it: "
            f"Resource({model.__name__}, can_view=...)."
        )
    if len(mapper.primary_key) != 1:
        raise ValueError(f"The panel can't show {model.__name__}: its key has several columns.")
    key = mapper.get_property_by_column(mapper.primary_key[0]).key
    if key in hidden:
        raise ValueError(f"The panel can't show {model.__name__}: its key is hidden.")
    chosen = {column.key for column in resource.columns}
    if _is_secret(mapper.column_attrs[key]) and key not in chosen:
        raise ValueError(
            f"{model.__name__}.{key} sounds secret, but is the key that addresses show. If it "
            "isn't secret, list it in columns=."
        )
    listed = [_checked(resource, attribute, hidden) for attribute in resource.columns]
    choices = _choices(resource, hidden)
    fields = {
        attr.key: _field(getattr(model, attr.key), resource.labels, by_table, choices)
        for attr in mapper.column_attrs
        if attr.key not in hidden and (attr.key in listed or not _is_secret(attr))
    }
    named = tenant_name_of(model, tenant_names)
    if named is not None and tenant in fields and fields[tenant].points_to is None:
        fields[tenant] = _tenant_field(fields[tenant], named, resource.labels, by_table)
    if unknown := sorted(resource.labels.keys() - fields.keys()):
        raise ValueError(f"labels= names {unknown[0]!r}, which {model.__name__} doesn't show.")
    if unknown_choices := sorted(choices.keys() - fields.keys()):
        raise ValueError(
            f"choices= names {unknown_choices[0]!r}, which {model.__name__} doesn't show."
        )
    if resource.search is None:
        search = [f.column for f in fields.values() if _is_text(f.column)]
    else:
        search = [getattr(model, _checked(resource, a, hidden)) for a in resource.search]
        if wrong := [column.key for column in search if not _is_text(column)]:
            raise ValueError(f"A search can't look in {model.__name__}.{wrong[0]}: it isn't text.")
    if resource.title is None:
        named = (fields[name] for name in _TITLES if name in fields)
        title = next((f for f in named if _is_text(f.column)), None)
    else:
        title = fields.get(_checked(resource, resource.title, hidden))
        if title is None or not _is_text(title.column):
            raise ValueError(
                f"title= needs a text column of {model.__name__} that the panel shows, "
                f"not {resource.title.key!r}."
            )
    deletes = resource.can_delete is not no_one
    if deletes:
        _check_deletion(mapper)
    create_form, edit_form = _forms(resource, fields, hidden)
    shown = listed or list(fields)[:_LIST_LENGTH]
    if not listed and tenant is not None and tenant in fields and tenant not in shown:
        shown.append(tenant)
    return Section(
        name=name,
        label=resource.label or _label(_table(model).name),
        singular=resource.singular or _label(snake(model.__name__)),
        title=title,
        model=model,
        key=getattr(model, key),
        fields=tuple(fields.values()),
        listed=tuple(fields[name] for name in shown),
        search=tuple(search),
        search_references=resource.search is None or bool(resource.search),
        rules=tuple(resource.rules),
        tenant=tenant,
        across_tenants=_across_tenants(resource, hidden),
        reads_tenants=of_tenants,
        can_view=ability(resource.can_view or anyone),
        can_create=ability(resource.can_create),
        can_edit=ability(resource.can_edit),
        can_delete=ability(resource.can_delete),
        create_form=create_form,
        edit_form=edit_form,
        deletes=deletes,
        restores=deletes and issubclass(model, SoftDeletes),
    )


def _forms(
    resource: Resource[Any], fields: Mapping[str, Field], hidden: frozenset[str]
) -> tuple[Form | None, Form | None]:
    """Return the form for a new record and the one for changing it."""
    name, asked = resource.model.__name__, list(fields)
    if resource.fields is not None:
        asked = [_checked(resource, attribute, hidden) for attribute in resource.fields]
    tenant = tenant_of(resource.model)
    if tenant is not None:
        if resource.can_create is not no_one and tenant not in fields:
            raise ValueError(
                f"The panel can't create a {name}: it has to ask for {tenant!r}, which is hidden "
                "or sounds secret."
            )
        # First, because the choices of other fields depend on it.
        asked = [tenant, *(key for key in asked if key != tenant)]
    known = [fields[key] for key in asked if key in fields]
    uploads = _uploads(resource, fields, hidden)
    if clash := [key for key in uploads if fields[key].choices]:
        raise ValueError(f"{name}.{clash[0]} can't be in both uploads= and choices=.")
    forms = [
        form_of(resource.model, known, creating=creating, uploads=uploads, tenant=tenant)
        if rule is not no_one
        else None
        for creating, rule in ((True, resource.can_create), (False, resource.can_edit))
    ]
    inputs = {item.name for form in forms if form for item in form.inputs}
    listed = [attribute.key for attribute in resource.fields or ()]
    if missing := [key for key in listed if key not in inputs]:
        raise ValueError(f"fields= lists {name}.{missing[0]}, which no form can change.")
    if (resource.can_create is not no_one or resource.can_edit is not no_one) and (
        unused := [key for key in uploads if key not in inputs]
    ):
        raise ValueError(f"uploads= names {name}.{unused[0]}, which no form can change.")
    names = [rule.name for rule in resource.rules]
    if checked := [key for key in names if key.split(".")[0] in uploads]:
        raise ValueError(f"rules= checks {checked[0]!r}: give the rule to its Upload instead.")
    if unknown := [key for key in names if key.split(".")[0] not in inputs]:
        raise ValueError(f"rules= checks {unknown[0]!r}, which no form for a {name} asks for.")
    _check_rules(resource, tenant)
    _check_references(resource, fields, inputs)
    return forms[0], forms[1]


def _check_rules(resource: Resource[Any], tenant: str | None) -> None:
    """Refuse rules that would look among the rows of the wrong tenant."""
    name = resource.model.__name__
    for field_rule in resource.rules:
        for rule in field_rule.rules:
            if isinstance(rule, InTenant) and tenant is None:
                raise ValueError(f"in_tenant() checks {name}, which has no orm.TenantOwned.")
            if isinstance(rule, Unique | Exists) and tenant is not None:
                kind = type(rule).__name__
                raise ValueError(
                    f"rules= has {kind}() for {name}.{field_rule.name}, which doesn't know the "
                    f"tenant of the record. Write in_tenant(lambda key: {kind}(..., "
                    f"where={{{tenant!r}: key}}))."
                )


def _check_references(
    resource: Resource[Any], fields: Mapping[str, Field], names: set[str]
) -> None:
    """Refuse a form that could take a record of another tenant without the panel noticing."""
    model, tenant = resource.model, tenant_of(resource.model)
    free = {tenant, *(attribute.key for attribute in resource.across_tenants)}
    if tenant is None:
        return
    for name in sorted(set(names) - free):
        if why := why_unchecked(model, fields[name].column):
            raise ValueError(
                f"The panel can't check that {model.__name__}.{name} stays in the tenant of the "
                f"record: {why}. Leave it out with fields=, or allow records of every tenant with "
                f"across_tenants=({model.__name__}.{name},)."
            )


def _across_tenants(resource: Resource[Any], hidden: frozenset[str]) -> frozenset[str]:
    """Return the names of the references that aren't kept in the tenant of the record."""
    names = [_checked(resource, attribute, hidden) for attribute in resource.across_tenants]
    tenant = tenant_of(resource.model)
    for name in names:
        if tenant in (None, name) or owned_target(getattr(resource.model, name)) is None:
            raise ValueError(
                f"across_tenants= names {resource.model.__name__}.{name}, which is no reference "
                "from one record with a tenant to another."
            )
    return frozenset(names)


def _choices(
    resource: Resource[Any], hidden: frozenset[str]
) -> dict[str, tuple[tuple[Any, str], ...]]:
    """Validate and normalize ``Resource(choices=...)`` by column name."""
    model, mapper = resource.model, sa.inspect(resource.model)
    result: dict[str, tuple[tuple[Any, str], ...]] = {}
    for target, spec in resource.choices.items():
        if isinstance(target, str):
            if target not in mapper.column_attrs:
                raise ValueError(
                    f"choices= names {target!r}, which is not a column of {model.__name__}."
                )
            if target in hidden:
                raise ValueError(
                    f"{model.__name__}.{target} is hidden or encrypted, so the panel can't show it."
                )
            key = target
        else:
            key = _checked(resource, target, hidden)
        column = getattr(model, key)
        items = _normalize_choices(column, spec)
        if not items:
            raise ValueError(f"choices= for {model.__name__}.{key} must not be empty.")
        seen: list[Any] = []
        for value, _label_text in items:
            if any(existing == value and type(existing) is type(value) for existing in seen):
                raise ValueError(f"choices= for {model.__name__}.{key} repeats {value!r}.")
            seen.append(value)
        result[key] = items
    return result


def _normalize_choices(
    column: InstrumentedAttribute[Any], spec: ChoiceSpec
) -> tuple[tuple[Any, str], ...]:
    if isinstance(spec, type) and issubclass(spec, Enum):
        try:
            python = column.type.python_type
        except NotImplementedError:
            python = None
        use_member = python is spec
        return tuple(
            (member if use_member else member.value, _label(member.name)) for member in spec
        )
    if isinstance(spec, Mapping):
        return tuple((value, str(label)) for value, label in spec.items())
    return tuple((value, str(label)) for value, label in spec)


def _uploads(
    resource: Resource[Any], fields: Mapping[str, Field], hidden: frozenset[str]
) -> dict[str, Upload]:
    """Return the uploads by the name of their column, each of which can hold a path."""
    uploads = {}
    for attribute, upload in resource.uploads.items():
        key = _checked(resource, attribute, hidden)
        name = f"{resource.model.__name__}.{key}"
        shown = fields.get(key)
        if shown is None or not _is_text(shown.column) or shown.column.foreign_keys:
            raise ValueError(f"uploads= needs a text column that the panel shows, not {name}.")
        if isinstance(upload.rule, InTenant):
            raise ValueError(
                f"The Upload of {name} can't have in_tenant() as its rule, which only works in "
                "rules=. Give it a FileRule."
            )
        if folder := upload.directory.strip("/"):
            try:  # now, not at the first upload
                normalize_storage_path(folder)
            except StorageError as exc:
                raise ValueError(f"uploads= has a bad folder for {name}: {exc}") from exc
        length = getattr(plain_type(shown.column), "length", None)
        needed = len(f"{upload.directory.strip('/')}/") + _FILE_NAME
        if length is not None and length < needed:
            raise ValueError(f"{name} is too short for a path: make it {needed} or longer.")
        uploads[key] = upload
    return uploads


def _check_deletion(mapper: Mapper[Any]) -> None:
    """Refuse models whose records the panel couldn't delete, or not in the way that it says."""
    name = mapper.class_.__name__
    keeps = issubclass(mapper.class_, SoftDeletes)
    if not keeps and any(issubclass(m.class_, SoftDeletes) for m in mapper.self_and_descendants):
        raise ValueError(
            f"can_delete= needs orm.SoftDeletes on {name} itself, because a subclass has it."
        )
    # Deleting for good follows every cascade. SoftDeletes only sets a date.
    seen, queue = set[Mapper[Any]](), [] if keeps else [mapper]
    while queue:
        for part in queue.pop().self_and_descendants:
            if part in seen:
                continue
            seen.add(part)
            if part.class_ is not mapper.class_ and issubclass(part.class_, SoftDeletes):
                raise ValueError(
                    f"The panel can't delete a {name}: a cascade would delete a "
                    f"{part.class_.__name__} for good, which orm.SoftDeletes forbids."
                )
            queue += [r.mapper for r in part.relationships if r.cascade.delete]


def _checked(
    resource: Resource[Any], attribute: InstrumentedAttribute[Any], hidden: frozenset[str]
) -> str:
    """Return the name of a column that the app listed, if it may be shown."""
    mapper, name = sa.inspect(resource.model), attribute.key
    if name not in mapper.column_attrs or not mapper.isa(attribute.parent.mapper):
        raise ValueError(f"{attribute} is not a column of {resource.model.__name__}.")
    if name in hidden:
        raise ValueError(f"{attribute} is hidden or encrypted, so the panel can't show it.")
    return name


def _field(
    column: InstrumentedAttribute[Any],
    labels: Mapping[str, str],
    by_table: dict[sa.Table, str],
    choices: Mapping[str, tuple[tuple[Any, str], ...]],
) -> Field:
    points_to = _points_to(column, by_table)
    return Field(
        name=column.key,
        label=labels.get(column.key) or _field_label(column.key, refers=points_to is not None),
        column=column,
        sortable=not isinstance(plain_type(column), sa.JSON | sa.LargeBinary),
        points_to=points_to,
        choices=choices.get(column.key, ()),
    )


def _tenant_field(
    field: Field, named: TenantName, labels: Mapping[str, str], by_table: dict[sa.Table, str]
) -> Field:
    """Return the tenant's field as a reference to what names the tenants."""
    label = labels.get(field.name) or _field_label(field.name, refers=True)
    if section := by_table.get(_table(named.model)):
        return replace(field, label=label, points_to=section)
    return replace(field, label=label, named_by=named)


def _field_label(name: str, *, refers: bool) -> str:
    if refers and name.endswith("_id") and len(name) > 3:
        name = name.removesuffix("_id")
    return _label(name)


def _points_to(column: InstrumentedAttribute[Any], by_table: dict[sa.Table, str]) -> str | None:
    keys = KeysOfParents(sa.inspect(column.class_).iterate_to_root())
    for key in getattr(column, "foreign_keys", ()):
        try:
            target = key.column
        except NoReferencedTableError:  # the app has no model for that table
            continue
        if target.primary_key and target.table in by_table and not keys.are_one(key.parent, target):
            return by_table[target.table]
    return None


def _is_secret(attr: ColumnProperty[Any]) -> bool:
    """Return whether a field or its column has a name that stands for a secret."""
    return any(names_secret(str(name)) for name in (attr.key, *(c.key for c in attr.columns)))


def names_secret(name: str) -> bool:
    """Return whether any part of a name stands for a secret, such as in ``password_hash``."""
    given = snake(name).split("_")
    single = [word.removesuffix("s") for word in given]
    return (
        any(part in "".join(given) for part in _SECRET_PARTS)
        or not _SECRET_WORDS.isdisjoint(single)
        or any(
            is_secret_key(run, extra_secret_keys=_SECRET_NAMES)
            for words in (given, single)
            for run in _runs(words)
        )
    )


def _runs(words: list[str]) -> Iterator[str]:
    """Return every part of a name: ``a_b_c`` has ``a``, ``a_b``, ``a_b_c``, ``b`` and so on."""
    for start, end in combinations(range(len(words) + 1), 2):
        yield "_".join(words[start:end])


def _is_text(column: InstrumentedAttribute[Any]) -> bool:
    # An enum is stored as text too, but compares with its members only.
    return isinstance(column.type, sa.String) and not isinstance(column.type, sa.Enum)


def _label(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()
