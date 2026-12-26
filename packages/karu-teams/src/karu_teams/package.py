"""What the package adds to an app."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from karu import Registrar, require_app

from karu_teams.commands import GrantCommand, RevokeCommand, RolesCommand
from karu_teams.migrations import MIGRATIONS
from karu_teams.roles import Role, roles_by_name, team_roles_by_name
from karu_teams.settings import Settings


@dataclass(frozen=True, slots=True)
class TeamsPackage:
    """Add with ``Options(packages=(TeamsPackage(roles=(...)),))``."""

    roles: Sequence[Role] = ()
    """The roles that someone can have in the whole app. Nobody has one until it is granted."""

    team_roles: Sequence[Role] = ()
    """The roles inside a team. An "owner", who may do everything there, always exists."""

    def register(self, r: Registrar) -> None:
        settings = Settings(
            roles=roles_by_name(self.roles), team_roles=team_roles_by_name(self.team_roles)
        )
        r.services(settings)
        r.migrations(*MIGRATIONS)
        r.commands(GrantCommand(), RevokeCommand(), RolesCommand())
        if self.roles or self.team_roles:
            r.on_startup(_check_users)


def _check_users() -> None:
    if require_app("karu_teams").users is None:
        raise ValueError(
            "TeamsPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )
