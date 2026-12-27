"""What the package adds to an app."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from karu import Registrar, require_app
from karu.auth import Ability
from karu.session import StartSession

from karu_teams.commands import (
    GrantCommand,
    PruneInvitationsCommand,
    RevokeCommand,
    RolesCommand,
)
from karu_teams.invitation_mail import checked_invitation_url
from karu_teams.migrations import MIGRATIONS
from karu_teams.pages.routes import routes_at
from karu_teams.roles import Role, roles_by_name, team_roles_by_name
from karu_teams.rules import Rule, is_verified
from karu_teams.settings import Settings

_HERE = Path(__file__).parent
_JOIN = "/join?token={token}"


@dataclass(frozen=True, slots=True)
class TeamsPackage:
    """Add with ``Options(packages=(TeamsPackage(roles=(...)),))``."""

    roles: Sequence[Role] = ()
    """The roles that someone can have in the whole app. Nobody has one until it is granted."""

    team_roles: Sequence[Role] = ()
    """The roles inside a team. An "owner", who may do everything there, always exists."""

    invitation_url: str = _JOIN
    """The page that the mail of an invitation links to. ``{token}`` goes after a ``?``: logs keep
    the path of a request. A path begins at ``APP_URL``. It can be a full address too. With another
    one than the default, the app has its own page there, and the package leaves out ``/join``."""

    pages: bool = True
    """Whether an app with ``team_roles`` gets the pages where members use their teams."""

    can_create: Rule = is_verified
    """Who may make a team on these pages, given the signed-in user. By default everyone, but with
    a user model that is a ``MustVerifyEmail`` only after they verified their address."""

    home: str = "/teams/{team}/members"
    """Where the pages send people who made, chose or joined a team, such as
    ``"/teams/{team}/projects"``. The slug of the team replaces ``{team}``."""

    links: Sequence[tuple[str, str]] = ()
    """The app's own links for the menu at the top of these pages, each a label and a path, such
    as ``(("Notifications", "/notifications"),)``. Mark a label with ``gettext_noop()`` to have it
    translated."""

    home_label: str = ""
    """What the tab to ``home`` is called on a team's pages. By default "Overview"."""

    session: StartSession = field(default_factory=StartSession)
    """The same as in the app's own middleware, if that gives ``StartSession`` a store."""

    def register(self, r: Registrar) -> None:
        settings = Settings(
            roles=roles_by_name(self.roles),
            team_roles=team_roles_by_name(self.team_roles),
            invitation_url=checked_invitation_url(self.invitation_url),
            home=_checked_home(self.home),
            can_create=_ability(self.can_create),
            links=tuple((label, _checked_path(path)) for label, path in self.links),
            home_label=self.home_label,
        )
        r.services(settings)
        r.migrations(*MIGRATIONS)
        r.commands(GrantCommand(), RevokeCommand(), RolesCommand(), PruneInvitationsCommand())
        r.views("teams", _HERE / "views")
        r.translations(_HERE / "locales")
        if self.pages and self.team_roles:
            r.vendor_assets("teams", _HERE / "assets")
            r.bare(routes_at(self.session, joins=self.invitation_url == _JOIN))
        if self.roles or self.team_roles:
            r.on_startup(_check_users)


def _ability(rule: Rule) -> Ability[Any]:
    return rule if isinstance(rule, Ability) else Ability(rule)


def _is_path(address: str) -> bool:
    return re.fullmatch(r"/(?![/\\])[^\s\\{}]*", address) is not None


def _checked_path(path: str) -> str:
    """Return a link of the menu, or raise if it isn't a path of this app."""
    if not _is_path(path):
        raise ValueError(
            f"TeamsPackage(links=...) takes paths of the app that begin with '/', not {path!r}."
        )
    return path


def _checked_home(home: str) -> str:
    """Return the address to go to, or raise if it isn't one of this app."""
    if not _is_path(home.replace("{team}", "x")):
        raise ValueError(
            f"TeamsPackage(home={home!r}) must be a path of the app that begins with '/', such as "
            "'/teams/{team}/projects'."
        )
    return home


def _check_users() -> None:
    if require_app("karu_teams").users is None:
        raise ValueError(
            "TeamsPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )
