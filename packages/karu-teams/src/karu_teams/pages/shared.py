"""What several of the pages need."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from karu import require_app
from karu.auth import user as signed_in
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, redirect

from karu_teams.accounts import Account, account_of, address_of
from karu_teams.current import current_team
from karu_teams.forms import label_of
from karu_teams.members import has_one_owner, team_role, teams_of
from karu_teams.models import Team
from karu_teams.roles import MANAGE_MEMBERS, OWNER, Role
from karu_teams.settings import current_settings

__all__ = [
    "Rights",
    "home_of",
    "is_only_owner",
    "name_of",
    "own_rights",
    "page",
    "path_of",
    "role_text",
    "team_page",
    "tell",
    "to",
    "unusable_account_text",
    "verification_address",
]


@dataclass(frozen=True, slots=True)
class Rights:
    """What the signed-in member may do in the current team."""

    role: Role | None
    account: Account | None

    @property
    def label(self) -> str:
        return role_text(self.role)

    @property
    def can_manage(self) -> bool:
        """Whether they may invite people, and change and remove members."""
        return self.role is not None and self.role.allows(MANAGE_MEMBERS)

    @property
    def is_owner(self) -> bool:
        """Whether they may rename and delete the team."""
        return self.role is OWNER


async def is_only_owner(rights: Rights) -> bool:
    """Whether the member who has these rights is the one owner, who can't leave."""
    return rights.is_owner and await has_one_owner(current_team())


async def own_rights() -> Rights:
    user = signed_in()
    return Rights(await team_role(current_team(), user), await account_of(user))


def role_text(role: Role | None) -> str:
    """Return what people read for a role whose stored name isn't known here."""
    return _("No role") if role is None else label_of(role, role.name)


async def page(name: str, data: dict[str, Any] | None = None, *, status: int = 200) -> Response:
    """Render a page. A layout of the app gets ``my_teams`` too, to show and switch the team."""
    user = signed_in()
    settings = current_settings()
    shared = {
        "app_links": [(_(label), path) for label, path in settings.links],
        "home_label": _(settings.home_label) if settings.home_label else "",
        "my_teams": await teams_of(user),
        "app_menu": _app_menu(),
        "is_guest": user is None,
        "on_team_list": name == "teams::teams/index",
    }
    return view(name, {**shared, **(data or {})}, status=status)


async def team_page(name: str, rights: Rights, data: dict[str, Any] | None = None) -> Response:
    """Render a page of the current team."""
    team = current_team()
    shared = {"team": team, "rights": rights, "home": _own_home(team)}
    return await page(name, {**shared, **(data or {})})


def _app_menu() -> dict[str, str]:
    """Return what the header links to in the app: its ``dashboard`` and its ``logout`` route.

    Logging out changes something, so it needs a form: ``logout_method`` is what that form sends.
    An app whose ``logout`` route takes only GET, or has neither route, gets no button.
    """
    app = require_app("karu_teams")
    menu = {}
    if dashboard := path_of("dashboard"):
        menu["dashboard"] = dashboard
    if logout := path_of("logout"):
        methods = next(row.methods for row in app.route_entries() if row.name == "logout")
        method = next((one for one in ("DELETE", "POST") if one in methods), None)
        if method is not None:
            menu["logout"] = logout
            menu["logout_method"] = method
    return menu


def home_of(team: Team) -> str:
    """Return where people go who made, chose or joined a team."""
    address = require_app("karu_teams").urls.to(
        current_settings().home.replace("{team}", team.slug)
    )
    # Without the host: the browser stays on the one it is on, also when that isn't APP_URL.
    return urlunsplit(urlsplit(address)._replace(scheme="", netloc=""))


def _own_home(team: Team) -> str:
    """Return the home of a team if that is a page of the app, and not one of these."""
    home = home_of(team)
    members = require_app("karu_teams").urls.route_path("teams.members.index", team.slug)
    return "" if home == members else home


def name_of(user: Any) -> str:  # noqa: ANN401 - a user of the app
    """Return what other members read for a user: the address, or else the id."""
    return address_of(user) or f"#{user.auth_id()}"


def path_of(name: str) -> str | None:
    """Return the address of a route of the app, or None if there is none that needs no values."""
    urls = require_app("karu_teams").urls
    if not urls.has(name):
        return None
    try:
        return urls.route_path(name)
    except (KeyError, ValueError):  # such as "/{locale}/logout"
        return None


def verification_address() -> str | None:
    """Return the app's page that asks someone to verify their address, if it has one."""
    return path_of("verification.notice")


def unusable_account_text() -> str:
    """Say why nothing can be stored for this account. Only who runs the app can change it."""
    return _("Your account can't join or own a team yet. Ask the people who run this app.")


def tell(request: Request, key: str, message: str) -> None:
    """Show a message on the next page: ``status`` for good news, and ``error``.

    That can be a page of the app, and React pages find it in another place than templates.
    """
    request.session.flash(key, message)
    request.app.inertia.flash(key, message, request=request)


def to(request: Request, route: str, *params: object, **query: object) -> Response:
    """Send the browser to ``teams.<route>`` after a form."""
    return redirect(request.app.urls.route_path(f"teams.{route}", *params, **query), status=303)
