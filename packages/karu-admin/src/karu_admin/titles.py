"""Names records by their title, instead of by their key."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from karu import db, services_of
from karu.auth import allows
from karu.orm import SoftDeletes

from karu_admin.display import shortened, text_of
from karu_admin.fields import Field
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.tenant_names import TenantName
from karu_admin.tenants import across

__all__ = ["MOST_CHOICES", "choices_of", "named_target", "referring_to", "titles_of"]

MOST_CHOICES = 200
"""A record is chosen from a list if there are at most this many."""


async def named_target(field: Field) -> Section | TenantName | None:
    """Return what a field refers to, if its records have titles the user may see."""
    target = field.named_by
    if field.points_to is not None:
        target = services_of(Settings).sections[field.points_to]
    if target is None or not target.title:
        return None
    return target if await allows(target.can_view) else None


async def titles_of(section: Section | TenantName, keys: Iterable[Any]) -> dict[Any, str]:
    """Return the titles of the records with these keys, those of them that have one."""
    wanted = {key for key in keys if key is not None}
    if section.title is None or not wanted:
        return {}
    query = sa.select(section.key, section.title.column).where(section.key.in_(wanted))
    if isinstance(section, Section) and section.restores:
        query = query.execution_options(with_trashed=True)  # the panel shows deleted ones too
    async with db.session(read_only=True) as session:
        with across(section.reads_tenants):
            found = await session.execute(query)
    return {key: _short(title) for key, title in found if title not in (None, "")}


async def choices_of(
    section: Section | TenantName, *where: sa.ColumnElement[bool]
) -> list[tuple[Any, str]] | None:
    """Return the key and name of every record, or None if there are too many to list.

    ``where`` narrows down which ones."""
    if (title := section.title) is None:
        return None
    query = sa.select(section.key, title.column).where(*where)
    query = query.order_by(title.column, section.key).limit(MOST_CHOICES + 1)
    async with db.session(read_only=True) as session:
        with across(section.reads_tenants):
            found = list(await session.execute(query))
    if len(found) > MOST_CHOICES:
        return None
    return [(key, _short(title) or text_of(key)) for key, title in found]


async def referring_to(section: Section, term: str) -> tuple[list[sa.ColumnElement[bool]], bool]:
    """Return how to find the records that refer to one whose title has ``term`` in it.

    The second value is whether that reads the rows of tenants, which the user may see then.
    """
    parts: list[sa.ColumnElement[bool]] = []
    reads_tenants = False
    for field in section.fields if section.search_references else ():
        target = await named_target(field)
        if target and target.title:
            matching = sa.select(target.key)
            matching = matching.where(target.title.column.icontains(term, autoescape=True))
            shows_deleted = isinstance(target, Section) and target.restores
            if not shows_deleted and issubclass(target.key.parent.mapper.class_, SoftDeletes):
                # Also in the list of deleted records, whose query takes deleted rows along.
                matching = matching.where(target.key.parent.mapper.class_.deleted_at.is_(None))
            parts.append(field.column.in_(matching))
            reads_tenants |= target.reads_tenants
    return parts, reads_tenants


def _short(title: object) -> str:
    return "" if title is None else shortened(text_of(title))
