"""The roles of the app, read once at startup."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from karu import services_of
from karu.auth import Ability

from karu_teams.roles import EVERY_PERMISSION, MANAGE_MEMBERS, Role, checked_name

__all__ = ["Settings", "current_settings"]


@dataclass(frozen=True, slots=True)
class Settings:
    """What ``TeamsPackage`` was given. Read it with ``current_settings()``."""

    roles: Mapping[str, Role]
    team_roles: Mapping[str, Role]
    invitation_url: str
    """The page that the mail of an invitation links to, with ``{token}`` where the token goes."""

    home: str
    """Where people go who made or joined a team, with ``{team}`` where its slug goes."""

    can_create: Ability[Any]
    """Who may make a team on the pages."""

    links: tuple[tuple[str, str], ...] = ()
    """The app's own menu links, each a label and a path."""

    home_label: str = ""
    """The name of the tab to ``home``, if not "Overview"."""

    def role(self, name: str) -> Role:
        """Return an app-wide role by its name, or raise if the app doesn't define it."""
        return _find(self.roles, name, "in this app")

    def team_role(self, name: str) -> Role:
        """Return a role inside a team by its name, or raise if the app doesn't define it."""
        return _find(self.team_roles, checked_name(name, "role"), "inside a team")

    def require_permission(self, permission: str) -> None:
        """Raise if no app-wide role names this permission, because then it may be a typo."""
        _require_named(self.roles, permission, "roles")

    def require_team_permission(self, permission: str) -> None:
        """Raise if no role inside a team names this permission."""
        if permission != MANAGE_MEMBERS:  # the package itself knows this one
            _require_named(self.team_roles, permission, "team_roles")


def _find(roles: Mapping[str, Role], name: str, where: str) -> Role:
    if (role := roles.get(name)) is None:
        known = ", ".join(roles) or "none"
        raise ValueError(f"There is no role {name!r} {where}. Its roles: {known}.")
    return role


def _require_named(roles: Mapping[str, Role], permission: str, option: str) -> None:
    """``"*"`` doesn't count as a name: it would cover a typo too."""
    if not any(permission in role.permissions for role in roles.values()):
        raise ValueError(
            f"No role names the permission {permission!r}. Check its spelling, or add it to a "
            f"role in TeamsPackage({option}=...), also to one that has {EVERY_PERMISSION!r}."
        )


def current_settings() -> Settings:
    """Return the settings of the active app."""
    try:
        return services_of(Settings)
    except KeyError as exc:
        raise LookupError(
            "This app has no roles: add TeamsPackage(roles=...) to Options(packages=...)."
        ) from exc
