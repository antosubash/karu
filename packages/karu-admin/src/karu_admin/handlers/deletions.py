"""Deleting a record, and undoing it for models with ``orm.SoftDeletes``."""

from __future__ import annotations

import sqlalchemy as sa
from karu import db, orm, services_of
from karu.auth import authorize
from karu.db import DBError, ForeignKeyViolationError, NotNullViolationError, UniqueViolationError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect
from sqlalchemy.orm.exc import StaleDataError

from karu_admin.accounts import forbid_protected, is_operator
from karu_admin.cascades import MOST, Lost, also_deleted
from karu_admin.display import key_text, text_of
from karu_admin.history import of_record
from karu_admin.lookup import find_record, find_section, is_outdated
from karu_admin.pages import page
from karu_admin.settings import Settings
from karu_admin.tenants import save
from karu_admin.titles import titles_of
from karu_admin.urls import address


async def create(request: Request) -> Response:
    """Ask before deleting a record, and say what else would go."""
    section = await find_section(request)
    async with db.session(read_only=True) as session:
        record = await find_record(session, section, request)
        await authorize(section.can_delete, record)
        await forbid_protected(record, operator=await is_operator())
        key = getattr(record, section.key.key)
        # SoftDeletes only sets a date, so nothing else goes.
        lost = []
        if not section.restores:
            with orm.all_tenants():  # a shared record takes the rows of every tenant along
                lost = await also_deleted(session, record)
    return await page(
        "records/delete",
        {
            "section": section,
            "key": (await titles_of(section, [key])).get(key) or text_of(key),
            "also": _named(lost),
            "back": address("records.show", section.name, key_text(key)),
            "send_to": address("deletions.store", section.name, key_text(key)),
        },
    )


def _named(lost: list[Lost]) -> list[dict[str, str]]:
    """Call the tables as the panel calls their models, where it shows them."""
    sections = services_of(Settings).sections.values()
    labels = {sa.inspect(s.model).local_table.name: s.label for s in reversed(list(sections))}
    return [
        {
            "label": labels.get(one.table, one.table.replace("_", " ").capitalize()),
            "rows": _("more than {n}", n=MOST) if one.rows > MOST else str(one.rows),
        }
        for one in sorted(lost, key=lambda one: one.table)
    ]


async def store(request: Request) -> Response:
    """Delete the record, as the app's own code does with ``session.delete()``."""
    section = await find_section(request)
    try:
        async with db.session() as session:
            record = await find_record(session, section, request, lock=True)
            await authorize(section.can_delete, record)
            operator = await is_operator()
            await forbid_protected(record, operator=operator)  # SoftDeletes leaves no trace below
            key = key_text(getattr(record, section.key.key))
            session.add(of_record("record.delete", section, record))
            with orm.all_tenants():  # this only looks for what the relationships take with it
                await session.delete(record)
            # What the relationships take with it, before the database is told.
            for gone in list(session.deleted):
                await forbid_protected(gone, operator=operator)
            # Deleting for good also reads and changes what refers to the record, in every tenant.
            await save(session, of_tenants=section.reads_tenants or bool(session.deleted))
    except (ForeignKeyViolationError, NotNullViolationError):
        request.session.flash("admin_problem", _("Other records still need this one."))
    except (DBError, StaleDataError) as exc:
        if not is_outdated(exc):
            raise
        request.session.flash(
            "admin_problem",
            _("Someone else changed this record just now. Try again."),
        )
    else:
        request.session.flash("admin_status", _("The record is deleted."))
        return redirect(address("records.index", section.name), status=303)
    return redirect(address("records.show", section.name, key), status=303)


async def destroy(request: Request) -> Response:
    """Restore a deleted record."""
    section = await find_section(request)
    try:
        async with db.session() as session:
            record = await find_record(session, section, request, deleted=True, lock=True)
            await authorize(section.can_delete, record)
            key = key_text(getattr(record, section.key.key))
            operator = await is_operator()
            record.deleted_at = None
            session.add(of_record("record.restore", section, record))
            await save(session, of_tenants=section.reads_tenants)
            await forbid_protected(record, operator=operator)  # as the account is once it is back
    except UniqueViolationError:
        request.session.flash("admin_problem", _("Another record has one of its values now."))
    except (DBError, StaleDataError) as exc:
        if not is_outdated(exc):
            raise
        request.session.flash(
            "admin_problem",
            _("Someone else changed this record just now. Try again."),
        )
    else:
        request.session.flash("admin_status", _("The record is restored."))
    return redirect(address("records.show", section.name, key), status=303)
