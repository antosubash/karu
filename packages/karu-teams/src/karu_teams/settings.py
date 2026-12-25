"""The roles of the app, read once at startup."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from karu import services_of

from karu_teams.roles import EVERY_PERMISSION, Role

__all__ = ["Settings", "current_settings"]


@dataclass(frozen=True, slots=True)
class Settings:
    """What ``TeamsPackage`` was given. Read it with ``current_settings()``."""

    roles: Mapping[str, Role]

    def role(self, name: str) -> Role:
        """Return a role by its name, or raise if the app doesn't define it."""
        if (role := self.roles.get(name)) is None:
            known = ", ".join(self.roles) or "none"
            raise ValueError(f"There is no role {name!r} in this app. Its roles: {known}.")
        return role

    def require_permission(self, permission: str) -> None:
        """Raise if no role names this permission, because then it may be a typo.

        ``"*"`` doesn't count: it would cover the typo too.
        """
        if not any(permission in role.permissions for role in self.roles.values()):
            raise ValueError(
                f"No role names the permission {permission!r}. Check its spelling, or add it to a "
                f"role in TeamsPackage(roles=...), also to one that has {EVERY_PERMISSION!r}."
            )


def current_settings() -> Settings:
    """Return the settings of the active app."""
    try:
        return services_of(Settings)
    except KeyError as exc:
        raise LookupError(
            "This app has no roles: add TeamsPackage(roles=...) to Options(packages=...)."
        ) from exc
