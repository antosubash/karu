"""Register / login / me. Login is throttled per (email, IP-network) via the rate limiter."""

from __future__ import annotations

from auction import tokens
from auction.models import User
from auction.settings import AuctionSettings
from auction.validation import LoginForm, RegisterForm, register_rules
from karu import model
from karu.auth import ModelUsers, SessionGuard
from karu.auth import user as auth_user
from karu.validation import validate_request
from karu.web import Request, Response, UnauthorizedError, created
from karu.web import json as json_response


def user_provider() -> ModelUsers[User]:
    return ModelUsers(User, remember_token_col="remember_token_hash")  # noqa: S106 - column name


def guard() -> SessionGuard[User]:
    return SessionGuard(user_provider())


def _auth_payload(r: Request, user: User) -> dict[str, object]:
    ttl = r.app.services_of(AuctionSettings).token_ttl
    return {"user": user, "token": tokens.issue_token(user, ttl), "expires_in": ttl}


async def register(r: Request) -> Response:
    form = await validate_request(r, RegisterForm, *register_rules())
    hashed = await r.app.hasher.make(form.password)
    user = await model.create(
        User, {"name": form.name.strip(), "email": form.email.strip().lower(), "password": hashed}
    )
    return created(_auth_payload(r, user))


async def login(r: Request) -> Response:
    form = await validate_request(r, LoginForm)
    user = await guard().attempt_throttled(r, form.email, form.password)
    if user is None:
        raise UnauthorizedError("Invalid credentials.")
    return json_response(_auth_payload(r, user))


async def me(r: Request) -> Response:
    del r
    return json_response({"user": auth_user(User)})
