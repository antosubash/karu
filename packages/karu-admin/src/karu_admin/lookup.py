"""Finds the model and the record that an address names."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from karu import orm, services_of
from karu.auth import authorize
from karu.db import DBError
from karu.errors import NotFoundError
from karu.web import Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, undefer
from sqlalchemy.orm.exc import StaleDataError

from karu_admin.display import key_from
from karu_admin.resources import Section
from karu_admin.settings import Settings
from karu_admin.tenants import across, without_tenants


async def find_section(request: Request) -> Section:
    """Return the section in the address, if the user may see it."""
    section = services_of(Settings).sections.get(request.path_value("section"))
    if section is None:
        raise NotFoundError
    await authorize(section.can_view)
    return section


async def find_record(
    session: AsyncSession,
    section: Section,
    request: Request,
    *,
    deleted: bool = False,
    lock: bool = False,
) -> Any:  # noqa: ANN401 - one of the app's models
    """Return the whole model, to change it or to ask a rule about it.

    With ``lock``, someone else who does the same at this moment waits, and then sees the change.
    """
    query = sa.select(section.model).options(undefer("*"))  # a rule may read any column
    if section.tenant is None:
        query = query.options(*without_tenants(section.model))
    query = among(query, section, deleted=deleted)
    key = key_from(request.path_value("record"))
    with across(section.reads_tenants):
        if lock:
            # PostgreSQL refuses a lock in the queries that some relations load with, so the
            # row is locked without them, and then read again as the model loads it.
            tables = sa.inspect(section.model).tables
            locking = query.options(lazyload("*")).with_for_update(of=tables)
            session.expunge(await orm.from_key(session, locking, key, by=section.key))
        return await orm.from_key(session, query, key, by=section.key)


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


def is_outdated(exc: DBError | StaleDataError) -> bool:
    """Return True if someone else changed or removed the record after it was read."""
    return isinstance(exc, StaleDataError) or isinstance(exc.__cause__, StaleDataError)
