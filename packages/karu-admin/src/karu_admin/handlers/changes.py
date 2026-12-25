"""Adding a record and changing one."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import sqlalchemy as sa
from karu import db, services_of
from karu.auth import authorize
from karu.db import (
    CheckViolationError,
    DBError,
    ForeignKeyViolationError,
    NotNullViolationError,
    UniqueViolationError,
)
from karu.db.errors import is_unusable_value
from karu.i18n import gettext as _
from karu.validation import Exists, FieldRule, ValidationError, field
from karu.web import Request, Response, redirect
from sqlalchemy.ext.asyncio import AsyncSession

from karu_admin.display import key_text, text_of
from karu_admin.forms import Form, Input, build
from karu_admin.lookup import find_record, find_section
from karu_admin.pages import page
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.urls import address


async def create(request: Request) -> Response:
    """Show an empty form."""
    section = await find_section(request)
    await authorize(section.can_create)
    form = _given(section.create_form)
    return await _show_form(section, form, lambda item: item.default)


async def store(request: Request) -> Response:
    """Add a record, as the app's own code does with the model's constructor."""
    section = await find_section(request)
    await authorize(section.can_create)
    form = _given(section.create_form)
    values = await form.read(request, *_references(section, form))
    async with _saving(request) as session:
        session.add(record := build(section.model, values))
        await session.flush()
        key = key_text(getattr(record, section.key.key))
    request.session.flash("admin_status", _("The record is saved."))
    return redirect(address("records.show", section.name, key), status=303)


async def edit(request: Request) -> Response:
    """Show the form with the record's values."""
    section = await find_section(request)
    async with db.session(read_only=True) as session:
        record = await find_record(session, section, request)
        await authorize(section.can_edit, record)
    form, key = _given(section.edit_form), getattr(record, section.key.key)
    return await _show_form(section, form, lambda item: getattr(record, item.field.name), key)


async def update(request: Request) -> Response:
    """Save the fields that were changed, and leave the others to whoever changes them now."""
    section = await find_section(request)
    async with _saving(request) as session:
        record = await find_record(session, section, request)
        await authorize(section.can_edit, record)
        form = _given(section.edit_form)
        values = await form.read(request, *_references(section, form))
        for item in form.inputs:
            name = item.field.name
            if name in values and not item.is_same(values[name], getattr(record, name)):
                setattr(record, name, values[name])
        key = key_text(getattr(record, section.key.key))
    request.session.flash("admin_status", _("The record is saved."))
    return redirect(address("records.show", section.name, key), status=303)


def _given(form: Form | None) -> Form:
    if form is None:
        raise RuntimeError("Without a form, no rule lets anyone in here.")
    return form


async def _show_form(
    section: Section,
    form: Form,
    value_of: Callable[[Input], Any],
    key: Any = None,  # noqa: ANN401 - of any type
) -> Response:
    if key is None:
        send_to = address("changes.store", section.name)
        back = address("records.index", section.name)
    else:
        send_to = address("changes.update", section.name, key_text(key))
        back = address("records.show", section.name, key_text(key))
    inputs = [
        {
            "name": item.field.name,
            "label": item.field.label,
            "kind": item.kind,
            "required": item.required,
            "choices": item.choices,
            "long": isinstance(item.field.column.type, sa.Text),
            "value": item.text(value_of(item)),
        }
        for item in form.inputs
    ]
    data = {"section": section, "inputs": inputs, "send_to": send_to, "back": back}
    return await page("records/form", {**data, "key": None if key is None else text_of(key)})


def _references(section: Section, form: Form) -> list[FieldRule]:
    """Check that the records that this one refers to exist, where the panel has their model."""
    sections = services_of(Settings).sections
    targets = {
        item.field.name: sections[item.field.points_to]
        for item in form.inputs
        if item.field.points_to
    }
    return [
        field(name, Exists(target.model, column=target.key.key)) for name, target in targets.items()
    ]


@asynccontextmanager
async def _saving(request: Request) -> AsyncGenerator[AsyncSession]:
    """Save at the end, and send people back to the form if the database refuses the values."""
    try:
        async with db.session() as session:
            yield session
    except DBError as exc:
        if isinstance(exc, UniqueViolationError):
            problem = _("Another record already has one of these values.")
        elif isinstance(exc, ForeignKeyViolationError):
            problem = _("One of these values refers to a record that doesn't exist.")
        elif isinstance(exc, CheckViolationError | NotNullViolationError) or is_unusable_value(exc):
            problem = _("The database can't store one of these values.")
        else:
            raise
        sent = await request.all_input()
        raise ValidationError({"record": [problem]}, old_input=sent) from exc
