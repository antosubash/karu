"""An app with two users, for the tests of what a browser keeps for one of them."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from karu.pwa import OncePerSubmission
from karu.routing import Router
from karu.session import EncryptCookies, StartSession, ValidateCSRFToken
from karu.web import Request, Response, html, redirect

__all__ = ["LoginRoutes", "People", "Person"]


@dataclass
class Person:
    name: str
    password: str = "hash"
    token: str | None = None

    def auth_id(self) -> str:
        return self.name

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.token

    def set_remember_token(self, token: str | None) -> None:
        self.token = token


@dataclass
class People:
    """The ``Users`` of the app, in memory."""

    known: dict[str, Person] = field(
        default_factory=lambda: {name: Person(name) for name in ("ada", "bob")}
    )

    async def find_by_id(self, user_id: int | str) -> Person | None:
        return self.known.get(str(user_id))

    async def find_by_email(self, email: str) -> Person | None:
        return self.known.get(email)

    async def update_remember_token(self, user: Person, raw_token: str | None) -> None:
        self.known[user.name].token = raw_token

    async def update_password(
        self, user: Person, hashed_password: str, *, verified: str | None = None
    ) -> bool:
        self.known[user.name].password = hashed_password
        return True


async def _login(request: Request) -> Response:
    person = await request.app.users.find_by_id(request.path_value("name"))
    remember = "remember" in request.query_params
    await request.app.session_guard.login(request, person, remember=remember)
    return redirect("/form")


async def _logout(request: Request) -> Response:
    await request.app.session_guard.logout(request)
    return redirect("/form")


async def _expire(request: Request) -> Response:
    """End the session as time does: nobody logs out."""
    request.session.invalidate()
    return html("Expired")


class LoginRoutes:
    """Routes in a session. ``GET`` logs in and out here, to keep the tests short."""

    def __init__(self, add: Any) -> None:
        self._add = add

    def __call__(self, router: Router) -> None:
        def register(group: Router) -> None:
            group.get("/login/{name}", _login)
            group.get("/logout", _logout)
            group.get("/expire", _expire)
            self._add(group)

        router.middleware(
            EncryptCookies(), StartSession(), ValidateCSRFToken(), OncePerSubmission()
        ).group(register)
