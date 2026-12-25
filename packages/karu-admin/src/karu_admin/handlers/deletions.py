"""Deleting a record, and undoing it for models with ``orm.SoftDeletes``."""

from __future__ import annotations

from karu import db
from karu.auth import authorize
from karu.db import DBError, ForeignKeyViolationError, NotNullViolationError, UniqueViolationError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect
from sqlalchemy.orm.exc import StaleDataError

from karu_admin.accounts import forbid_protected, is_operator
from karu_admin.display import key_text
from karu_admin.history import of_record
from karu_admin.lookup import find_record, find_section, is_outdated
from karu_admin.urls import address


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
            await session.delete(record)
            # What the relationships take with it, before the database is told.
            for gone in list(session.deleted):
                await forbid_protected(gone, operator=operator)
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
            await session.flush()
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
