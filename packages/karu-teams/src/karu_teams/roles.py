"""Roles, which an app defines in its code: a name, and what it lets people do."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from karu.i18n import gettext_noop

EVERY_PERMISSION = "*"
MAX_NAME = 64
"""The length of the column that stores the name of a role."""

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")

__all__ = [
    "EVERY_PERMISSION",
    "MANAGE_MEMBERS",
    "MAX_NAME",
    "OWNER",
    "Role",
    "checked_name",
    "roles_by_name",
    "team_roles_by_name",
]


@dataclass(frozen=True, slots=True, init=False)
class Role:
    """A named set of permissions: ``Role("staff", "app:operate", label="Staff")``.

    ``"*"`` gives every permission. ``label`` is what people read instead of the name, and
    ``description`` is what they read about the role where one is chosen.
    """

    name: str
    permissions: tuple[str, ...]
    label: str | None
    description: str | None

    def __init__(
        self,
        name: str,
        *permissions: str,
        label: str | None = None,
        description: str | None = None,
    ) -> None:
        given = (
            EVERY_PERMISSION if p == EVERY_PERMISSION else checked_name(p, "permission")
            for p in permissions
        )
        # The class is frozen, so its own __init__ can't assign either.
        object.__setattr__(self, "name", checked_name(name, "role"))
        object.__setattr__(self, "permissions", tuple(dict.fromkeys(given)))
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "description", description)

    def allows(self, permission: str) -> bool:
        """Return whether the role has this permission."""
        return EVERY_PERMISSION in self.permissions or permission in self.permissions


def checked_name(name: str, kind: str) -> str:
    """Return the name of a role or permission as plain text, or raise if it can't be one."""
    if not isinstance(name, str):
        raise TypeError(f"The name of a {kind} is text, not {type(name).__name__}: {name!r}.")
    plain = str.__str__(name)  # a member of a StrEnum becomes the text that it stands for
    if len(plain) > MAX_NAME or not _NAME.fullmatch(plain):
        raise ValueError(
            f"{plain!r} can't be the name of a {kind}. Use 1 to {MAX_NAME} letters, digits and "
            "'_', '.', ':' or '-', and begin with a letter or digit."
        )
    return plain


OWNER = Role("owner", EVERY_PERMISSION, label=gettext_noop("Owner"))
"""The role of whoever makes a team. Every team has at least one, and an app can't change it."""

MANAGE_MEMBERS = "members:manage"
"""The permission to invite people to a team, and to change and remove its members."""


def team_roles_by_name(roles: Iterable[Role]) -> dict[str, Role]:
    """Return the roles inside a team by name, the owner's first."""
    found = roles_by_name(roles, "team_roles")
    if OWNER.name in found:
        raise ValueError(
            f"TeamsPackage(team_roles=...) can't have a role named {OWNER.name!r}. Every team has "
            "that one already, and it may do everything."
        )
    return {OWNER.name: OWNER, **found}


def roles_by_name(roles: Iterable[Role], option: str = "roles") -> dict[str, Role]:
    """Return the roles by name, or raise if two have the same one."""
    if isinstance(roles, Role):
        raise TypeError(f"Pass the roles as a tuple: {option}=(Role({roles.name!r}, ...),).")
    found: dict[str, Role] = {}
    for role in roles:
        if not isinstance(role, Role):
            raise TypeError(f"Expected a Role in TeamsPackage({option}=...), got {role!r}.")
        if role.name in found:
            raise ValueError(
                f"TeamsPackage({option}=...) has two roles with the name {role.name!r}."
            )
        found[role.name] = role
    return found
