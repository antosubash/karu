"""Guards the accounts of those who can use the panel against the other people in it.

Whoever can change an account's address can set it to their own, reset the password and sign in as
that person. So only an operator may change, delete or restore someone else's account if it can use
the panel, and only an operator may save a change that lets an account use it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import sqlalchemy as sa
from karu import orm, require_app, services_of
from karu.auth import ModelUsers, allows, user
from karu.errors import ForbiddenError
from karu.i18n import gettext as _
from sqlalchemy.orm import Mapper

from karu_admin.access import has_membership
from karu_admin.settings import Settings

_DEFAULT_SCHEMAS = frozenset({None, "main", "public"})
"""What SQLite and PostgreSQL call the schema of a table that doesn't name one."""

__all__ = [
    "email_note",
    "forbid_protected",
    "id_field",
    "is_operator",
    "is_protected",
    "keeps_accounts",
    "refusal",
]


def id_field(model: type[Any], users: type[Any]) -> str | None:
    """Return the field of ``model`` that holds a user's id, or None if it holds no users.

    Tables are compared by name, because another ``DeclarativeBase`` can map the same one. Naming
    the database's default schema is the same as naming none.
    """
    mine, theirs = sa.inspect(model), sa.inspect(users)
    shared = [
        (m, t)
        for m in mine.tables
        for t in theirs.tables
        if isinstance(m, sa.Table)
        and isinstance(t, sa.Table)
        and m.name == t.name
        and _schema(m) == _schema(t)
    ]
    if not shared:
        return None
    key = theirs.get_property_by_column(theirs.primary_key[0])
    ids = {(mapped.name, c.name) for mapped, t in shared for c in key.columns if c.table is t}
    for attribute in mine.column_attrs:
        if any(
            isinstance(c, sa.Column) and (getattr(c.table, "name", ""), c.name) in ids
            for c in attribute.columns
        ):
            return attribute.key
    raise ValueError(
        f"The panel can't change {model.__name__}: it is stored with the users, but doesn't map "
        f"their key, {theirs.primary_key[0].name!r}."
    )


def keeps_accounts(model: type[Any]) -> bool:
    """Return whether records of this model can be user accounts."""
    users = _users_model()
    return users is not None and id_field(model, users) is not None


def _schema(table: sa.Table) -> str | None:
    return None if table.schema in _DEFAULT_SCHEMAS else table.schema


async def is_operator() -> bool:
    """Ask whether the signed-in user is an operator. Ask before changing anything.

    A rule that reads the database would otherwise see a promotion that isn't saved yet.
    """
    return await allows(services_of(Settings).can_operate)


async def is_protected(record: object, *, operator: bool) -> bool:
    """Return whether the signed-in user may not change this record, because of whose it is.

    It reads the account as the open transaction has it, so it also tells after a flush whether
    a change made the account one that needs an operator.
    """
    model = _users_model()
    if model is None or (field := id_field(type(record), model)) is None:
        return False
    settings, users = services_of(Settings), require_app("karu_admin").users
    if users is None or operator:
        return False
    if isinstance(users, ModelUsers):
        key = getattr(record, field)
    elif callable(auth_id := getattr(record, "auth_id", None)):
        key = auth_id()
    else:
        return True
    if key is None:
        return False
    with orm.all_tenants():  # an account that isn't found would count as unprotected
        account = await users.find_by_id(key)
    if _is_own(key):
        return account is not None and await allows(settings.can_operate, user=account)
    # A stale membership counts too: whoever can change the account could make it valid again.
    if await has_membership(key):
        return True
    return account is not None and (
        await allows(settings.can_enter, user=account)
        or await allows(settings.can_operate, user=account)
    )


async def forbid_protected(record: object, *, operator: bool) -> None:
    """Answer with a 403 if the signed-in user may not change this record's account."""
    if await is_protected(record, operator=operator):
        raise ForbiddenError


def refusal(record: object) -> str:
    """Return why a change that would leave an account protected isn't saved."""
    model = _users_model()
    field = None if model is None else id_field(type(record), model)
    if field is not None and _is_own(getattr(record, field)):
        return _("Only an operator can make an account an operator.")
    return _("Only an operator can give an account access to the admin panel.")


async def email_note(model: type[Any], fields: Iterable[str], key: object) -> str:
    """Return the warning for a form that can change the address that someone was let in with."""
    users, mine = require_app("karu_admin").users, _users_model()
    if not isinstance(users, ModelUsers) or mine is None or id_field(model, mine) is None:
        return ""
    address = sa.inspect(mine).columns[users.email_field].name
    columns = sa.inspect(model).columns
    if not any(columns[name].name == address for name in fields) or not await has_membership(key):
        return ""
    if _is_own(key):
        return _(
            "You were let into the admin panel with this email address. If you change it, you "
            "are shut out until someone runs admin:grant with the new one."
        )
    return _(
        "This person was let into the admin panel with this email address. If you change it, "
        "they are shut out until someone runs admin:grant with the new one."
    )


def _is_own(key: object) -> bool:
    """Return whether this is the id of the signed-in user."""
    current = user()
    return current is not None and str(current.auth_id()) == str(key)


def _users_model() -> type[Any] | None:
    """Return the class of the app's users, if SQLAlchemy maps it."""
    users = require_app("karu_admin").users
    if isinstance(users, ModelUsers):
        return users.model
    current = user()
    mapped = current is not None and isinstance(sa.inspect(type(current), raiseerr=False), Mapper)
    return type(current) if mapped else None
