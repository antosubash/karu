"""Adding a record and changing one."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from karu import db, jsonlib, services_of
from karu.auth import allows, authorize
from karu.db import (
    CheckViolationError,
    DBError,
    ForeignKeyViolationError,
    NotNullViolationError,
    UniqueViolationError,
)
from karu.db.errors import is_unusable_value
from karu.i18n import gettext as _
from karu.validation import Exists, FieldRule, Rule, UploadFile, ValidationError, field
from karu.web import Request, Response, redirect
from sqlalchemy.orm.exc import StaleDataError

from karu_admin.accounts import (
    email_note,
    forbid_protected,
    is_operator,
    is_protected,
    keeps_accounts,
    refusal,
)
from karu_admin.columns import single_lines
from karu_admin.display import key_text, text_of
from karu_admin.forms import Form, Input, is_taken, remove_box
from karu_admin.history import of_record
from karu_admin.lookup import find_record, find_section, is_outdated
from karu_admin.pages import page
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.tenant_names import TenantName
from karu_admin.tenants import (
    AcrossTenants,
    ExistsForCurrentTenant,
    InTenant,
    owned_target,
    save,
)
from karu_admin.titles import choices_of, named_target, titles_of
from karu_admin.uploads import StoredFiles, accept_for
from karu_admin.urls import address

_MARKS = "_shown"
"""The name of the hidden field that tells which values the page showed."""


async def create(request: Request) -> Response:
    """Show an empty form, or ask for the tenant first if other choices depend on it."""
    section = await find_section(request)
    await authorize(section.can_create)
    form, texts = _given(section.create_form), dict[str, str]()
    if section.tenant and (chosen := request.query_params.get(section.tenant)):
        texts[section.tenant] = chosen
    tenant = await _chosen_tenant(request, section, form, texts)
    if tenant is None and await _needs_tenant_first(section, form):
        wrong = {section.tenant or "": [_("This value can't be read.")]} if texts else None
        return await _show_form(section, form, texts, problems=wrong, asks_tenant=True)
    return await _show_form(section, form, texts, tenant=tenant)


async def store(request: Request) -> Response:
    """Add a record, as the app's own code does with the model's constructor."""
    section = await find_section(request)
    await authorize(section.can_create)
    form = _given(section.create_form)
    sent, operator = await _sent(request), await is_operator()
    tenant = await _chosen_tenant(request, section, form, sent)
    try:
        values = await form.read_new(request, sent, *await _rules(section, form, tenant))
        if tenant is None and _asks_tenant(section, form):  # so in_tenant() checked nothing
            raise ValidationError({section.tenant or "": [_("This value can't be read.")]})
        async with StoredFiles() as files:
            # Before the transaction: a slow upload must not keep other writers waiting.
            values = await files.store(form.uploads, values)
            async with db.session() as session:
                try:
                    record = _new_record(section, values)
                except ValueError as exc:
                    raise ValidationError(_at_field(section.model, values, exc)) from exc
                session.add(record)
                await save(session, of_tenants=section.reads_tenants)
                if await is_protected(record, operator=operator):
                    raise ValidationError({"": [refusal(record)]})
                session.add(of_record("record.create", section, record, values))
                key = key_text(getattr(record, section.key.key))
                files.keep()
    except (ValidationError, DBError) as exc:
        return await _show_form(section, form, sent, problems=_problems(exc), tenant=tenant)
    request.session.flash("admin_status", _("The record is saved."))
    return redirect(address("records.show", section.name, key), status=303)


async def edit(request: Request) -> Response:
    """Show the form with the record's values."""
    section = await find_section(request)
    form = section.edit_form
    async with db.session(read_only=True) as session:
        record = await find_record(session, section, request)
        await authorize(section.can_edit, record)
        await forbid_protected(record, operator=await is_operator())
        form = _given(form)
        texts = {item.name: item.text(getattr(record, item.name)) for item in form.inputs}
        marks = jsonlib.dumps(form.marks(record))
        key, tenant = getattr(record, section.key.key), _tenant_of(section, record)
    return await _show_form(section, form, {**texts, _MARKS: marks}, key=key, tenant=tenant)


async def update(request: Request) -> Response:
    """Save the fields that were changed, and leave the others to whoever changes them now."""
    section = await find_section(request)
    form, sent, key, tenant = section.edit_form, await _sent(request), None, None
    paths: dict[str, str] = {}  # of the files that the record has
    try:
        async with StoredFiles() as files:
            stored: dict[str, Any] = {}
            if form is not None and await _sends_files(request, form):
                record = await _editable(request, section)
                key, paths = getattr(record, section.key.key), _paths(form, record)
                tenant = _tenant_of(section, record)
                stored = await _store_chosen(request, section, form, sent, record, files)
            async with db.session() as session:
                lock = keeps_accounts(section.model)
                record = await find_record(session, section, request, lock=lock)
                await authorize(section.can_edit, record)
                operator = await is_operator()
                await forbid_protected(record, operator=operator)
                form, key = _given(form), getattr(record, section.key.key)
                paths, tenant = _paths(form, record), _tenant_of(section, record)
                rules = await _rules(section, form, tenant)
                values = await form.read_changes(request, sent, _shown(sent), record, *rules)
                values |= stored
                for name, value in values.items():
                    try:
                        setattr(record, name, value)
                    except ValueError as exc:
                        raise ValidationError({name: [_refusal(exc)]}) from exc
                if values:
                    session.add(of_record("record.update", section, record, values))
                    await save(session, of_tenants=section.reads_tenants)
                    if await is_protected(
                        record, operator=operator
                    ):  # as the account is with the change
                        raise ValidationError({"": [refusal(record)]})
                files.keep()
    except (ValidationError, DBError, StaleDataError) as exc:
        if form is None or key is None:
            raise
        texts, problems = {**sent, **paths}, _problems(exc)
        return await _show_form(section, form, texts, key=key, problems=problems, tenant=tenant)
    said = _("The record is saved.") if values else _("Nothing was changed.")
    request.session.flash("admin_status", said)
    return redirect(address("records.show", section.name, key_text(key)), status=303)


def _tenant_of(section: Section, record: object) -> Any:  # noqa: ANN401 - of any type
    return getattr(record, section.tenant) if section.tenant else None


async def _chosen_tenant(
    request: Request, section: Section, form: Form, texts: Mapping[str, str]
) -> Any:  # noqa: ANN401 - of any type
    """Return the tenant that a form for a new record names, or None."""
    if section.tenant is None:
        return None
    return await form.read_one(request, section.tenant, texts.get(section.tenant, ""))


def _asks_tenant(section: Section, form: Form) -> bool:
    """Return whether a form has a field for the tenant, which only one for a new record has."""
    return section.tenant is not None and section.tenant in {item.name for item in form.inputs}


def _new_record(section: Section, values: Mapping[str, Any]) -> Any:  # noqa: ANN401 - a model
    """Call the model's constructor, which often doesn't take the tenant."""
    late = {
        name: value
        for name, value in values.items()
        if name == section.tenant and not is_taken(section.model, name)
    }
    record = section.model(**{name: value for name, value in values.items() if name not in late})
    for name, value in late.items():
        setattr(record, name, value)
    return record


def _shares_tenant(section: Section, item: Input) -> bool:
    """Return whether what a field refers to has to belong to the tenant of the record."""
    if section.tenant is None or item.name in (section.tenant, *section.across_tenants):
        return False
    return owned_target(item.field.column) is not None


async def _needs_tenant_first(section: Section, form: Form) -> bool:
    """Return whether the choices of a field depend on the tenant, and that can be asked for."""
    if not _asks_tenant(section, form):
        return False
    for item in form.inputs:
        target = await named_target(item.field)
        if target is not None and _shares_tenant(section, item):
            return True
    return False


def _paths(form: Form, record: object) -> dict[str, str]:
    """Return the paths of the files that a record has, as the form shows them."""
    return {i.name: i.text(getattr(record, i.name)) for i in form.inputs if i.upload}


async def _sends_files(request: Request, form: Form) -> bool:
    return any([await request.file(name) is not None for name in form.uploads])


async def _editable(request: Request, section: Section) -> Any:  # noqa: ANN401 - a model
    """Return the record to change, if it may be changed, without locking it."""
    async with db.session(read_only=True) as session:
        record = await find_record(session, section, request)
        await authorize(section.can_edit, record)
        await forbid_protected(record, operator=await is_operator())
    return record


async def _store_chosen(
    request: Request,
    section: Section,
    form: Form,
    sent: Mapping[str, str],
    record: object,
    files: StoredFiles,
) -> dict[str, Any]:
    """Store the files of a change before its transaction, and return their paths.

    The values must be valid first. They are checked again in the transaction, against the
    record as it is then.
    """
    rules = await _rules(section, form, _tenant_of(section, record))
    values = await form.read_changes(request, sent, _shown(sent), record, *rules)
    chosen = {name: value for name, value in values.items() if isinstance(value, UploadFile)}
    return await files.store(form.uploads, chosen)


def _refusal(exc: ValueError) -> str:
    """Say what the model itself says about a value, such as in a method with ``@validates``."""
    return _("The app refused this: {reason}", reason=str(exc))


def _at_field(
    model: type[Any], values: Mapping[str, Any], refused: ValueError
) -> dict[str, list[str]]:
    """Say what the constructor refused at the field that it was about.

    The constructor doesn't name the field, so its assignments are repeated on a record of
    their own, up to the first that is refused. Only the very same message counts, so that
    nothing is said which the constructor didn't say.
    """
    record = sa.inspect(model).class_manager.new_instance()
    named = inspect.signature(model).parameters
    in_order = [name for name in named if name in values]
    for name in in_order + [name for name in values if name not in named]:
        try:
            setattr(record, name, values[name])
        except ValueError as exc:
            if str(exc) == str(refused):
                return {name: [_refusal(refused)]}
            break
        except Exception:  # it needs a whole record, so it can't be asked
            break
    return {"": [_refusal(refused)]}


def _given(form: Form | None) -> Form:
    if form is None:
        raise RuntimeError("Without a form, no rule lets anyone in here.")
    return form


async def _sent(request: Request) -> dict[str, str]:
    """Return the texts of the form. Karu gives None for an empty one."""
    form = await request.form()
    return {name: text if isinstance(text := form[name], str) else "" for name in form}


def _shown(sent: Mapping[str, str]) -> dict[str, str]:
    try:
        marks = jsonlib.loads(sent.get(_MARKS, ""))
    except ValueError:
        return {}
    return marks if isinstance(marks, dict) else {}


async def _show_form(
    section: Section,
    form: Form,
    texts: Mapping[str, str],
    *,
    key: Any = None,  # noqa: ANN401 - of any type
    problems: Mapping[str, list[str]] | None = None,
    tenant: Any = None,  # noqa: ANN401 - of any type
    asks_tenant: bool = False,
) -> Response:
    """Show the form, also after a mistake: a long text may not fit into the session.

    With ``asks_tenant`` it only has that field, and leads to the form with all of them.
    """
    items = [item for item in form.inputs if not asks_tenant or item.name == section.tenant]
    if asks_tenant:
        send_to = address("changes.create", section.name)
        back = address("records.index", section.name)
    elif key is None:
        send_to = address("changes.store", section.name)
        back = address("records.index", section.name)
    else:
        send_to = address("changes.update", section.name, key_text(key))
        back = address("records.show", section.name, key_text(key))
    by_name = {item.name: [] for item in items}
    general: list[str] = []
    for path, messages in (problems or {}).items():
        by_name.get(path.split(".")[0], general).extend(messages)  # "tags.0" belongs to "tags"
    note = "" if key is None else await email_note(section.model, by_name, key)
    inputs = [
        _described(
            item,
            texts.get(item.name, ""),
            by_name[item.name],
            creating=key is None,
            removing=remove_box(item.name) in texts,
        )
        for item in items
    ]
    single = await single_lines(section, items)
    for item, shown in zip(items, inputs, strict=True):
        # An <input> drops line breaks, also a lone "\r".
        if (
            item.name in single and not shown["long"] and "\r" not in shown["value"]
        ):  # a textarea keeps what is long already
            shown["kind"] = "line"
        await _offer(section, item, shown, tenant)
    title = "" if key is None else (await titles_of(section, [key])).get(key, text_of(key))
    return await page(
        "records/form",
        {
            "section": section,
            "inputs": inputs,
            "problems": general,
            "note": note,
            "marks": {"name": _MARKS, "value": texts.get(_MARKS, "")},
            "asks_tenant": asks_tenant,
            "owner": None if key is None else await _owner(section, tenant),
            "send_to": send_to,
            "back": back,
            "key": None if key is None else title,
        },
        status=422 if problems else 200,
    )


def _described(
    item: Input, text: str, problems: list[str], *, creating: bool, removing: bool
) -> dict[str, Any]:
    names = {
        name: _(item.choice_labels[name]) if name in item.choice_labels else text_of(value)
        for name, value in item.choices.items()
    }
    non_null_bool_default = (
        creating and not item.nullable and isinstance(item.default, bool) and item.kind == "choice"
    )
    if non_null_bool_default and text == "":
        text = item.text(item.default)
    return {
        "name": item.name,
        "label": item.field.label,
        "kind": item.kind,
        "required": item.required,
        "nullable": item.nullable,
        "optional_hint": not item.required and not non_null_bool_default,
        "otherwise": text_of(item.default) if creating else "",
        # The browser must not insist on a value that the record never had.
        "insists": item.required and (creating or (text != "" and not item.upload)),
        "accept": accept_for(item.upload.rule) if item.upload else "",
        "remove": remove_box(item.name),
        "removing": removing,
        "choices": names,
        "long": len(text) > 80 or "\n" in text or item.kind == "json",
        "value": text,
        "hint": "",
        "problems": problems,
    }


async def _owner(section: Section, tenant: Any) -> dict[str, str] | None:  # noqa: ANN401
    """Return the tenant of a record as the form shows it, which can't change it."""
    field = next((field for field in section.fields if field.name == section.tenant), None)
    if field is None:
        return None
    target = await named_target(field)
    names = await titles_of(target, [tenant]) if target else {}
    return {"label": field.label, "text": names.get(tenant) or text_of(tenant)}


async def _offer(
    section: Section,
    item: Input,
    shown: dict[str, Any],
    tenant: Any,  # noqa: ANN401 - of any type
) -> None:
    """Let a reference be chosen by name, where there aren't too many to choose from."""
    target, where = await named_target(item.field), []
    if target is None:
        return
    if target.tenant and _shares_tenant(section, item):
        if tenant is None:  # so nobody knows whose records to offer
            return
        where.append(getattr(target.model, target.tenant) == tenant)
    if (choices := await choices_of(target, *where)) is None:
        if isinstance(target, Section):
            in_list = any(field.name == target.key.key for field in target.listed)
            text = (
                _("Too many to choose from. Type the key that the list of {label} shows.")
                if in_list
                else _("Too many to choose from. Type the key from the address of one of {label}.")
            )
            shown["hint"] = text.replace("{label}", _(target.label))
        return
    names = {item.text(key): name for key, name in choices}  # as the form reads it back
    if (value := shown["value"]) and value not in names:  # one that is gone, or not one at all
        names[value] = value
    shown |= {"kind": "choice", "choices": names, "long": False}


async def _rules(section: Section, form: Form, tenant: Any) -> list[FieldRule]:  # noqa: ANN401
    """Return the app's rules, and that the records that this one refers to exist.

    The second needs the panel to have their model, or that to have a tenant as this one does.
    """
    rules = section.rules if section.tenant is None else _rules_for(section, form, tenant)
    sections = services_of(Settings).sections
    return [*rules] + [
        field(item.name, rule)
        for item in form.inputs
        if (rule := await _exists(section, item, _referred(sections, item), tenant))
    ]


def _referred(sections: Mapping[str, Section], item: Input) -> Section | TenantName | None:
    """Return what a field refers to, whether or not the user may see it."""
    return sections.get(item.field.points_to or "") or item.field.named_by


def _rules_for(section: Section, form: Form, tenant: Any) -> list[FieldRule]:  # noqa: ANN401
    """Return the app's rules for a record of this tenant.

    A form that asks for the tenant is refused without one, so ``in_tenant()`` can wait. Any other
    record without one is saved, so its rules have to run.
    """
    waits = tenant is None and _asks_tenant(section, form)
    return [
        field(
            one.name,
            *(
                AcrossTenants(rule.build(tenant)) if isinstance(rule, InTenant) else rule
                for rule in one.rules
                if not (waits and isinstance(rule, InTenant))
            ),
        )
        for one in section.rules
    ]


async def _exists(
    section: Section,
    item: Input,
    target: Section | TenantName | None,
    tenant: Any,  # noqa: ANN401 - of any type
) -> Rule | None:
    """Return the rule that a record exists, which this one may refer to."""
    if _shares_tenant(section, item) and (owned := owned_target(item.field.column)):
        model, name = owned
        of_tenant = {model.__tenant_column__: tenant}
        return AcrossTenants(Exists(model, column=name, where=of_tenant))
    if target is None:
        return None
    key = target.key.key
    if isinstance(target, TenantName) and target.reads_tenants:  # as its list and names are
        return AcrossTenants(Exists(target.model, column=key))
    if target.tenant is None:
        return Exists(target.model, column=key)
    if await allows(target.can_view):
        return AcrossTenants(Exists(target.model, column=key))
    return ExistsForCurrentTenant(target.model, column=key)


def _problems(exc: ValidationError | DBError | StaleDataError) -> dict[str, list[str]]:
    """Return what to tell about values that were refused. Raise any other error again."""
    if isinstance(exc, ValidationError):
        return {name: list(messages) for name, messages in exc.errors.items()}
    # A column's type refuses a value before it reaches the database, such as too long a number.
    refused_by_type = isinstance(exc.__cause__, ValueError | TypeError | LookupError)
    if is_outdated(exc):
        problem = _("Someone else changed this record just now. Try again.")
    elif isinstance(exc, UniqueViolationError):
        problem = _("Another record already has one of these values.")
    elif isinstance(exc, ForeignKeyViolationError):
        problem = _("One of these values refers to a record that doesn't exist.")
    elif isinstance(exc, NotNullViolationError):
        problem = _("The record needs a value that was left empty or isn't in this form.")
    elif isinstance(exc, CheckViolationError) or refused_by_type or is_unusable_value(exc):
        problem = _("The database can't store one of these values.")
    else:
        raise exc
    return {"": [problem]}
