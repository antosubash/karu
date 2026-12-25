"""The records of one of the app's models."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import partial
from typing import Any

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import allows
from karu.errors import NotFoundError
from karu.web import Request, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Bundle

from karu_admin.accounts import is_operator, is_protected
from karu_admin.display import key_from, key_text, shortened, text_of
from karu_admin.fields import Field
from karu_admin.lookup import among, find_record, find_section
from karu_admin.pages import page
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.urls import address

_PER_PAGE = 25
_MAX_SEARCH = 200


async def index(request: Request) -> Response:
    """List the records, with ``?q=`` to search, ``?sort=``, ``?page=`` and ``?deleted=1``."""
    section = await find_section(request)
    term = request.query_params.get("q", "").replace("\x00", "").strip()[:_MAX_SEARCH]
    field, descending = _sort(section, request.query_params.get("sort", ""))
    order = [section.key]  # also after another column, so that pages never overlap
    if field and field.name != section.key.key:
        order.insert(0, field.column)
    direction = sa.desc if descending else sa.asc
    deleted = bool(request.query_params.get("deleted"))
    query = among(_select(section, section.listed), section, deleted=deleted)
    query = query.order_by(*map(direction, order))
    if term:
        query = query.where(await _matches(section, term, deleted=deleted))
    async with db.session(read_only=True) as session:
        found = await orm.paginate(
            session, query, page=request.query_int("page", 1), per_page=_PER_PAGE
        )
    links = await _targets(section.listed)
    return await page(
        "records/index",
        {
            "section": section,
            "records": found.map(lambda record: _row(section, record, links)),
            "can_create": await allows(section.can_create),
            "term": term,
            "link": partial(_list_address, section, q=term, deleted=int(deleted)),
            "deleted": deleted,
            "sort": _sort_value(field, descending),
            "sorted_by": field,
            "descending": descending,
        },
    )


async def show(request: Request) -> Response:
    """Show every field of one record that may be shown."""
    section = await find_section(request)
    text = key_from(request.path_value("record"))
    state = section.model.deleted_at.is_not(None) if section.restores else sa.false()
    query = among(_select(section, section.fields, state), section, deleted=None)
    async with db.session(read_only=True) as session:
        key, *values, deleted = await orm.from_key(session, query, text, by=section.key)
        actions = await _actions(session, section, request, deleted=deleted)
    links = await _targets(section.fields)
    cells = [_cell(*pair, links) for pair in zip(section.fields, values, strict=True)]
    return await page(
        "records/show",
        {
            "section": section,
            "key": text_of(key),
            "cells": cells,
            "history_url": address("history.index", section=section.name, record=key_text(key)),
            **actions,
        },
    )


async def _find_key(section: Section, text: str, *, deleted: bool) -> Any:  # noqa: ANN401
    """Return the key that ``text`` writes, or None if there is no such record.

    This has its own session: PostgreSQL ends a transaction when a value doesn't fit the key.
    """
    query = among(_select(section, ()), section, deleted=deleted)
    try:
        async with db.session(read_only=True) as session:
            return (await orm.from_key(session, query, text, by=section.key))[0]
    except NotFoundError:
        return None


async def _actions(
    session: AsyncSession, section: Section, request: Request, *, deleted: bool
) -> dict[str, Any]:
    """Return where to edit, delete or restore the record, if the user may."""
    if not section.deletes and section.edit_form is None:
        return {}  # without reading the whole record, which a rule could need
    record = await find_record(session, section, request, deleted=deleted)
    if await is_protected(record, operator=await is_operator()):
        return {"protected": True}
    key, actions = key_text(getattr(record, section.key.key)), dict[str, Any]()
    if not deleted and await allows(section.can_edit, record):
        actions["edit_url"] = address("changes.edit", section.name, key)
    if await allows(section.can_delete, record):
        route = "deletions.destroy" if deleted else "deletions.create"
        actions["deletion"] = {"url": address(route, section.name, key), "deleted": deleted}
    return actions


def _select(
    section: Section, fields: Iterable[Field], *more: sa.ColumnElement[Any]
) -> sa.Select[Any]:
    """Select the key and these fields as one value, and leave the rest in the database.

    Loading whole models would also read their eager relations and the columns of subclasses.
    """
    return sa.select(Bundle("record", section.key, *(field.column for field in fields), *more))


def _sort(section: Section, value: str) -> tuple[Field | None, bool]:
    """Read ``?sort=name`` or ``?sort=-name``. Anything else lists the newest first."""
    field = section.sort_field(value.removeprefix("-"))
    return field, field is None or value.startswith("-")


def _sort_value(field: Field | None, descending: bool) -> str:
    if field is None:
        return ""
    return f"-{field.name}" if descending else field.name


def _list_address(section: Section, **query: object) -> str:
    """Return the address of a list, without the parameters that are empty."""
    given = {name: value for name, value in query.items() if value}
    return address("records.index", section.name, **given)


async def _matches(section: Section, term: str, *, deleted: bool) -> sa.ColumnElement[bool]:
    parts = [column.icontains(term, autoescape=True) for column in section.search]
    if (key := await _find_key(section, term, deleted=deleted)) is not None:
        parts.append(section.key == key)
    return sa.or_(sa.false(), *parts)


async def _targets(fields: Iterable[Field]) -> set[str]:
    """Return the sections that these fields point to and the user may see."""
    sections = services_of(Settings).sections
    names = {field.points_to for field in fields if field.points_to}
    return {name for name in names if await allows(sections[name].can_view)}


def _row(section: Section, record: Sequence[Any], links: set[str]) -> dict[str, Any]:
    key, *values = record
    cells = [_cell(*pair, links) for pair in zip(section.listed, values, strict=True)]
    return {
        "url": address("records.show", section.name, key_text(key)),
        "key": text_of(key),
        "cells": [{**cell, "text": shortened(cell["text"])} for cell in cells],
    }


def _cell(field: Field, value: Any, links: set[str]) -> dict[str, Any]:  # noqa: ANN401
    url = None
    if value is not None and field.points_to in links:
        url = address("records.show", field.points_to, key_text(value))
    return {"label": field.label, "text": text_of(value), "url": url}
