"""Deleting a record, and undoing it for models with ``orm.SoftDeletes``."""

from __future__ import annotations

from karu import db
from karu.auth import authorize
from karu.db import ForeignKeyViolationError, NotNullViolationError, UniqueViolationError
from karu.errors import NotFoundError
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect
from sqlalchemy.orm.exc import StaleDataError

from karu_admin.display import key_text
from karu_admin.lookup import find_record, find_section
from karu_admin.urls import address


async def store(request: Request) -> Response:
    """Delete the record, as the app's own code does with ``session.delete()``."""
    section = await find_section(request)
    try:
        async with db.session() as session:
            record = await find_record(session, section, request)
            await authorize(section.can_delete, record)
            key = key_text(getattr(record, section.key.key))
            await session.delete(record)
    except (ForeignKeyViolationError, NotNullViolationError):
        request.session.flash("admin_problem", _("Other records still need this one."))
        return redirect(address("records.show", section.name, key), status=303)
    request.session.flash("admin_status", _("The record is deleted."))
    return redirect(address("records.index", section.name), status=303)


async def destroy(request: Request) -> Response:
    """Restore a deleted record."""
    section = await find_section(request)
    try:
        async with db.session() as session:
            record = await find_record(session, section, request, deleted=True)
            await authorize(section.can_delete, record)
            key = key_text(getattr(record, section.key.key))
            record.deleted_at = None
    except UniqueViolationError:
        request.session.flash("admin_problem", _("Another record has one of its values now."))
    except StaleDataError as exc:  # someone else deleted it for good in the meantime
        raise NotFoundError from exc
    else:
        request.session.flash("admin_status", _("The record is restored."))
    return redirect(address("records.show", section.name, key), status=303)
