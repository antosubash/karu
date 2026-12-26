"""Who holds the stored roles in the whole app, and whether they still count."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from karu.i18n import gettext_noop

from karu_teams.access import Grant
from karu_teams.accounts import account_of, address_of, user_with_id
from karu_teams.roles import Role
from karu_teams.settings import current_settings

__all__ = ["Holder", "Standing", "holders"]


class Standing(Enum):
    """Whether a stored role still counts, in words that are translated where they are shown."""

    COUNTS = gettext_noop("yes")
    NO_ROLE = gettext_noop("no, the app has no such role")
    NO_ACCOUNT = gettext_noop("no, there is no such account")
    NO_TIME = gettext_noop("no, the account has nothing in created_at")
    OTHER_ACCOUNT = gettext_noop("no, it was given to an earlier account")


@dataclass(frozen=True, slots=True)
class Holder:
    """A stored role with what is known about its owner now."""

    grant: Grant
    role: Role | None
    """None if the app no longer defines it."""

    email: str
    """The address that the owner has now, or had if the account is gone."""

    standing: Standing


async def holders(grants: Iterable[Grant]) -> list[Holder]:
    """Look up who holds these roles. It asks for each user once."""
    people: dict[str, Any] = {}
    found = []
    for grant in grants:
        user_id = grant.account.user_id
        if user_id not in people:
            people[user_id] = await user_with_id(user_id)
        found.append(await _holder(grant, people[user_id]))
    return found


async def _holder(grant: Grant, user: Any) -> Holder:  # noqa: ANN401 - a user of the app, or None
    role, account = current_settings().roles.get(grant.role), await account_of(user)
    is_theirs = account is not None and account.owns(grant.account)
    if role is None:
        standing = Standing.NO_ROLE
    elif account is None:
        standing = Standing.NO_ACCOUNT
    elif not account.is_dated:
        standing = Standing.NO_TIME
    elif not is_theirs:
        standing = Standing.OTHER_ACCOUNT
    else:
        standing = Standing.COUNTS
    # Otherwise the id can be someone else's now, so show whose role it was.
    email = address_of(user) if is_theirs else grant.email
    return Holder(grant, role, email or "", standing)
