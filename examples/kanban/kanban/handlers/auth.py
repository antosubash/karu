"""Register / login / logout (classic Jinja2 forms: CSRF, flash, old input, redirect-back)."""

from __future__ import annotations

from kanban.auth import AuthService
from kanban.forms import LoginForm, RegisterForm
from kanban.models import User
from karu import model, services_of
from karu.auth import apply_pending_auth_cookies, redirect_intended
from karu.rate import TooManyAttemptsError
from karu.validation import Confirmed, Unique, field, validate_request
from karu.view import view
from karu.web import Request, Response, back, redirect


async def login_form(r: Request) -> Response:
    del r
    return view("auth/login", {"title": "Sign in"})


async def login(r: Request) -> Response:
    form = await validate_request(r, LoginForm)
    guard = services_of(AuthService).guard
    try:
        found = await guard.attempt_throttled(
            r, form.email.strip().lower(), form.password, remember=form.remember
        )
    except TooManyAttemptsError as exc:
        return view("auth/login", {"title": "Sign in", "throttled": exc.retry_after}, status=429)
    if found is None:
        if r.session is not None:
            r.session.flash_errors({"email": ["These credentials do not match our records."]})
            r.session.flash_input({"email": form.email})
        return back(r, "/login").with_status(303)
    return apply_pending_auth_cookies(redirect_intended(r, "/boards"))


async def register_form(r: Request) -> Response:
    del r
    return view("auth/register", {"title": "Create account"})


async def register(r: Request) -> Response:
    form = await validate_request(
        r,
        RegisterForm,
        field("email", Unique("users", "email")),
        field("password", Confirmed()),
    )
    hashed = await r.app.hasher.make(form.password)
    created = await model.create(
        User, {"name": form.name, "email": form.email.lower(), "password": hashed}
    )
    await services_of(AuthService).guard.login(r, created)
    return apply_pending_auth_cookies(redirect("/boards", status=303))


async def logout(r: Request) -> Response:
    await services_of(AuthService).guard.logout(r)
    return apply_pending_auth_cookies(redirect("/", status=303))
