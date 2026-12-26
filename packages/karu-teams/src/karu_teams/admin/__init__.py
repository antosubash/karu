"""Pages for the ``karu-admin`` panel: ``AdminPackage(pages=teams_pages(), ...)``.

This is the only part of the package that needs ``karu-admin``.
"""

from __future__ import annotations

from karu.i18n import gettext_noop

try:
    from karu_admin import AdminPages
except ModuleNotFoundError as exc:
    if exc.name != "karu_admin":
        raise
    raise ImportError(
        "karu_teams.admin adds pages to the admin panel, which isn't installed: uv add karu-admin"
    ) from exc

from karu_teams.admin.routes import role_routes, team_routes
from karu_teams.admin.shared import ROLES_PAGES, TEAMS_PAGES
from karu_teams.current import TeamOwned
from karu_teams.models import Team

__all__ = ["teams_pages"]


def teams_pages(*, teams: bool = True, roles: bool = True) -> tuple[AdminPages, ...]:
    """Return the pages "Teams" and "People and roles" for ``AdminPackage(pages=...)``.

    Leave one out with ``teams=False`` or ``roles=False``. Only those whom ``can_operate`` lets in
    see them: whoever gives roles in the whole app can give themselves every permission.

    With the pages about teams, they also see the names of teams instead of their ids in records
    of ``TeamOwned`` models that the panel lists, and choose a team from a list.
    """
    found = []
    if teams:
        found.append(
            AdminPages(
                name=TEAMS_PAGES,
                label=gettext_noop("Teams"),
                routes=team_routes,
                tenant_names={TeamOwned: Team.name},
            )
        )
    if roles:
        found.append(
            AdminPages(name=ROLES_PAGES, label=gettext_noop("People and roles"), routes=role_routes)
        )
    return tuple(found)
