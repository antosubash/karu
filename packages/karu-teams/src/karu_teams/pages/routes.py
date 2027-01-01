"""The addresses of the pages, and the middleware that they need."""

from __future__ import annotations

from collections.abc import Callable

from karu.auth import Authenticate, via
from karu.brand import ThemePreference
from karu.i18n import SetLocale
from karu.middleware import CacheHeaders, SecurityHeaders
from karu.routing import RouteGroup, Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken

from karu_teams.current import InTeam
from karu_teams.pages import (
    deletions,
    departures,
    invitations,
    joins,
    members,
    names,
    sessions,
    teams,
)
from karu_teams.pages.middleware import LoadInFull, login_address

__all__ = ["routes_at"]


def routes_at(session: StartSession, *, joins: bool) -> Callable[[Router], None]:
    """Return a function that registers the pages, with or without the one behind an invitation.

    They have no middleware of the app: it can be on some routes only, as in a React app.
    """

    def register(router: Router) -> None:
        before = len(router.routes)
        pages = router.name("teams.")
        _signed_in(pages, session).group(_team_pages)
        if joins:
            # Its address holds the token of the link, which no other site and no log may get.
            _anyone(pages, session, referrer_policy="no-referrer").group(_guest_pages)
            _signed_in(pages, session, referrer_policy="no-referrer").group(_join_pages)
        for route in router.routes[before:]:
            route.openapi(include_in_schema=False)

    return register


def _anyone(
    group: RouteGroup,
    session: StartSession,
    *,
    referrer_policy: str = "strict-origin-when-cross-origin",
) -> RouteGroup:
    """Return the group with what a page needs whether someone is signed in or not."""
    return group.middleware(
        SecurityHeaders(
            frame_options="DENY",
            content_security_policy=(
                "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'"
            ),
            referrer_policy=referrer_policy,
        ),
        CacheHeaders(cache_control="no-store"),
        EncryptCookies(),
        session,
        ThemePreference(),
        via(lambda request: request.app.session_guard.authenticate_request(request)).optional(),
        SetLocale(),  # after the user, who can have a preferred language
        ValidateCSRFToken(),
    )


def _signed_in(
    group: RouteGroup,
    session: StartSession,
    *,
    referrer_policy: str = "strict-origin-when-cross-origin",
) -> RouteGroup:
    return _anyone(group, session, referrer_policy=referrer_policy).middleware(
        Authenticate(redirect_to=login_address), LoadInFull()
    )


def _team_pages(router: Router) -> None:
    router.get("/teams", teams.index).name("index")
    router.get("/teams/new", teams.create).name("create")
    router.post("/teams/new", teams.store).name("store")
    router.prefix("/teams/{team}").middleware(InTeam()).group(_pages_of_a_team)


def _pages_of_a_team(router: Router) -> None:
    """Below ``members``, ``invitations`` and ``settings`` only: the rest belongs to the app."""
    router.get("/members", members.index).name("members.index")
    # The id of a user can be any text, so it isn't a part of the path.
    router.get("/members/edit", members.edit).name("members.edit")
    router.post("/members/edit", members.update).name("members.update")
    router.post("/members/remove", members.destroy).name("members.destroy")
    router.get("/invitations/new", invitations.create).name("invitations.create")
    router.post("/invitations/new", invitations.store).name("invitations.store")
    router.post("/invitations/{invitation}/resend", invitations.update).name("invitations.update")
    router.post("/invitations/{invitation}/cancel", invitations.destroy).name("invitations.destroy")
    router.get("/settings", names.edit).name("settings.edit")
    router.post("/settings", names.update).name("settings.update")
    router.get("/settings/delete", deletions.create).name("deletions.create")
    router.post("/settings/delete", deletions.store).name("deletions.store")
    router.get("/settings/leave", departures.create).name("departures.create")
    router.post("/settings/leave", departures.store).name("departures.store")


def _guest_pages(router: Router) -> None:
    """What someone needs who got an invitation and isn't signed in yet."""
    router.get("/join", joins.show).middleware(LoadInFull()).name("join.show")
    router.post("/join/continue", joins.create).name("join.continue")


def _join_pages(router: Router) -> None:
    router.post("/join", joins.store).name("join.store")
    router.post("/join/decline", joins.destroy).name("join.destroy")
    router.post("/join/sign-out", sessions.destroy).name("join.sign_out")
