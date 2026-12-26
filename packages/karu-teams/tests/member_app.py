"""The app with the pages for members, and the login that ``karu new --auth`` writes."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from html import unescape
from pathlib import Path
from typing import Any

from karu import db
from karu.auth import (
    Authenticate,
    RedirectIfAuthenticated,
    redirect_intended,
    require_user,
    send_verification_email,
    verify_email_request,
)
from karu.mail import make_verification_sender
from karu.middleware import MiddlewareStacks
from karu.options import Routes
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken, current_session
from karu.testing.web import TestResponse
from karu.web import Request, Response, html, redirect
from teams_app import Browser, User, add_user
from teams_models import TEAM_ROLES, new_team, routes, team_options

from karu_teams import Team, TeamsPackage

PAGES = TeamsPackage(team_roles=TEAM_ROLES)


def _form(title: str) -> Response:
    session = current_session()
    assert session is not None
    status, token = session.get("status", ""), session.token()
    email = session.old("email", "")
    fields = f'<input name="_token" value="{token}"><input name="email" value="{email}">'
    return html(f"<h1>{title}</h1><p>{status}</p>{fields}")


async def _login(_request: Request) -> Response:
    return _form("Log in")


async def _log_in(request: Request) -> Response:
    form = await request.form()
    user = await request.app.session_guard.attempt_throttled(
        request, str(form["email"]), str(form["password"])
    )
    assert user is not None
    return redirect_intended(request, "/dashboard")


async def _register(request: Request) -> Response:
    form = await request.form()
    password = await request.app.hasher.make(str(form["password"]))
    user = User(name="New", email=str(form["email"]), password=password, is_verified=False)
    async with db.session() as session:
        session.add(user)
    await request.app.session_guard.login(request, user)
    sender = make_verification_sender(request.app.mail, queue=True)
    await send_verification_email(request.app, user, "verification.verify", sender)
    return redirect("/verify-email", status=303)


async def _notice(_request: Request) -> Response:
    return _form("Check your mail")


async def _verify(request: Request) -> Response:
    await verify_email_request(request, require_user(User))
    return redirect_intended(request, "/dashboard")


async def _dashboard(_request: Request) -> Response:
    return _form("Dashboard")


async def _log_out(request: Request) -> Response:
    await request.app.session_guard.logout(request)
    return redirect("/login", status=303)


def _login_routes(router: Router) -> None:
    guests = router.middleware(RedirectIfAuthenticated(redirect_to="/dashboard"))
    guests.get("/login", _login).name("login")
    guests.get("/register", _login).name("register")
    guests.post("/login", _log_in)
    guests.post("/register", _register)
    members = router.middleware(Authenticate())
    members.get("/verify-email", _notice).name("verification.notice")
    members.get("/verify-email/{id}/{hash}", _verify).name("verification.verify")
    members.get("/dashboard", _dashboard).name("dashboard")
    members.delete("/logout", _log_out).name("logout")


def _web_routes(router: Router) -> None:
    """Like a React app, with the middleware on the routes and none in ``stacks.web``."""
    web = router.middleware(EncryptCookies(), StartSession(), ValidateCSRFToken())
    web.group(routes)
    web.group(_login_routes)


@asynccontextmanager
async def open_pages(
    database: str,
    package: TeamsPackage = PAGES,
    *,
    has_login: bool = True,
    more_routes: Callable[[Router], None] | None = None,
    locales: Path | None = None,
    **settings: str,
) -> AsyncGenerator[Browser]:
    """The app, which checks the tokens of forms too."""

    def middleware(_stacks: MiddlewareStacks) -> None:
        pass

    options = team_options(package, DB_URL=database, **settings)
    if locales is not None:
        options = replace(options, locales_path=str(locales))
    if has_login:
        options = replace(options, routes=Routes(web=_web_routes), middleware=middleware)
    if more_routes is not None:
        options = replace(options, routes=Routes(web=more_routes))
    async with Browser(options) as client, client.refresh_database():
        yield client


async def filled_team() -> tuple[Team, dict[str, User]]:
    """A team with an owner, and with people for each of its roles."""
    return await new_team(ada="admin", mia="member", vera="viewer")


async def outsider() -> User:
    return await add_user("otto@example.com")


def token_in(page: TestResponse) -> str:
    """The token against forged forms in a page."""
    found = re.search(r'name="_token" value="([^"]+)"', page.text)
    assert found is not None, page.text
    return unescape(found[1])


async def send(client: Browser, page: str, action: str, **fields: Any) -> TestResponse:
    """Send a form from a page as a browser does, and follow where it leads."""
    token = token_in(await client.get(page))
    answer = await client.post(
        action,
        data={"_token": token, **fields},
        headers={"referer": f"http://testserver{page}"},
    )
    if answer.status_code != 303:
        return answer
    return await client.get(answer.headers["location"])


__all__ = [
    "PAGES",
    "filled_team",
    "open_pages",
    "outsider",
    "send",
    "token_in",
]
