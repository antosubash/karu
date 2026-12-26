"""Remembers who changed what in the panel."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from karu import db, require_app, services_of
from karu.auth import ModelUsers, user
from karu.dates import now
from sqlalchemy import delete

from karu_admin.display import key_text
from karu_admin.models import AdminChange
from karu_admin.resources import Section
from karu_admin.settings import Settings

__all__ = ["PAGES_SECTION", "forget_before", "of_record", "of_setup", "record_change", "remember"]

PAGES_SECTION = "pages/"
"""Before the name of added pages in ``section``. A model's name can't have a slash."""

_TARGET_LENGTH = 500  # it is in an index, which can't have very long texts
_ACTION_LENGTH = 255  # the room in the column


async def record_change(
    pages: str, action: str, target: str, *, fields: Iterable[str] = ()
) -> None:
    """Write to the panel's history what someone did on added pages.

    ``pages`` is the name of the ``AdminPages``, ``action`` what was done, such as
    ``gettext_noop("Added a team")``, and ``target`` the name of what it was done to. ``fields``
    are the names of what changed. Never pass their values: the history outlives the record.

    Call it in the transaction of the change, so that both are saved or neither is.
    """
    if pages not in services_of(Settings).pages:
        raise ValueError(f"AdminPackage(pages=...) has no AdminPages called {pages!r}.")
    if not action or len(action) > _ACTION_LENGTH:
        raise ValueError(f"record_change() needs an action of up to {_ACTION_LENGTH} characters.")
    if isinstance(fields, str):
        raise TypeError(f"record_change(fields=...) takes several names, not the text {fields!r}.")
    entry = _by_user(
        action,
        target=target[:_TARGET_LENGTH],
        section=f"{PAGES_SECTION}{pages}",
        fields=", ".join(filter(None, fields)) or None,
    )
    async with db.session() as session:
        session.add(entry)


def of_setup(user_id: str, email: str) -> AdminChange:
    """Return the history entry for completing initial panel setup in the same transaction."""
    return AdminChange(
        made_at=now(),
        action="member.setup",
        target=email[:_TARGET_LENGTH],
        user_id=user_id,
        user_name=email,
    )


def of_record(action: str, section: Section, record: object, fields: Iterable[str] = ()) -> Any:  # noqa: ANN401
    """Return what to add to the session that changes the record, so that both are saved or none.

    It has the names of the fields and not their values, which would outlive the record.
    """
    key = key_text(getattr(record, section.key.key))
    return _by_user(action, target=key, section=section.name, fields=", ".join(fields) or None)


async def remember(action: str, target: str) -> None:
    """Store what someone just did to the running app, or a command to who may enter.

    It is done already and can't be undone, so an error here is reported and not raised.
    """
    try:
        async with db.session() as session:
            session.add(_by_user(action, target=target[:_TARGET_LENGTH]))
    except Exception as exc:
        await require_app("karu_admin").error_reporter.report(exc, phase="admin.history")


async def forget_before(moment: datetime) -> int:
    """Delete what was done before a time. Return how much that was."""
    async with db.session() as session:
        gone = await session.scalars(
            delete(AdminChange).where(AdminChange.made_at < moment).returning(AdminChange.id)
        )
        return len(gone.all())


def _by_user(action: str, **values: Any) -> AdminChange:  # noqa: ANN401
    current, users = user(), require_app("karu_admin").users
    if current is None:
        return AdminChange(made_at=now(), action=action, **values)
    # The address is stored too, because the account can be deleted later.
    name = getattr(current, users.email_field) if isinstance(users, ModelUsers) else None
    by = {"user_id": str(current.auth_id()), "user_name": name or str(current.auth_id())}
    return AdminChange(made_at=now(), action=action, **by, **values)
