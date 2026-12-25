"""Finds the model and the record that an address names."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from karu import orm, services_of
from karu.auth import authorize
from karu.errors import NotFoundError
from karu.web import Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from karu_admin.display import key_from
from karu_admin.fields import Field
from karu_admin.resources import Section
from karu_admin.settings import Settings


async def find_section(request: Request) -> Section:
    """Return the section in the address, if the user may see it."""
    section = services_of(Settings).sections.get(request.path_value("section"))
    if section is None:
        raise NotFoundError
    await authorize(section.can_view)
    return section


async def find_record(
    session: AsyncSession, section: Section, request: Request, *fields: Field, deleted: bool = False
) -> Any:  # noqa: ANN401 - one of the app's models
    """Return the whole model, to change it or to ask a rule about it.

    A column that the model loads later comes along if it is among ``fields``.
    """
    query = sa.select(section.model).options(*(undefer(field.column) for field in fields))
    query = among(query, section, deleted=deleted)
    return await orm.from_key(
        session, query, key_from(request.path_value("record")), by=section.key
    )


def among[T: tuple[Any, ...]](
    query: sa.Select[T], section: Section, *, deleted: bool | None
) -> sa.Select[T]:
    """Look among the current records, or the deleted ones that the panel can restore.

    ``None`` is for both.
    """
    if deleted is False or (deleted is None and not section.restores):
        return query
    if not section.restores:
        return query.where(sa.false())
    query = query.execution_options(with_trashed=True)
    return query.where(section.model.deleted_at.is_not(None)) if deleted else query
