# Build Login

Sign-up, login, logout, email verification and password reset for an app made by `karu new` with React pages. Karu has the parts; the handlers, pages and routes are yours. Follow the steps in order, and the app's own tests pass at the end.

The reference for each part is in [Validation and Security](validation-and-security.md#authentication--authorization-karuauth). With `--ssr`, add a `User` model, render templates and put `{{ csrf_field() }}` in each form. This guide is not for an app made with `--api`, which has no sessions: it signs requests in with [tokens](validation-and-security.md#authentication--authorization-karuauth) (`via()`).

## What the new app already has

- `app/models/user.py`: a `User` that can log in, and the `users` table with `email_verified_at`.
- `Options(users=ModelUsers(User, ...))` in `app/bootstrap.py`, which `Authenticate()` and `request.app.session_guard` use.
- The session, CSRF protection and the shared `auth` prop in `app/routes/web.py` and `app/middleware.py`.

## Tables

Only password reset needs a new one:

```bash
uv run python main.py make:migration create_password_reset_tokens
uv run python main.py make:handler Registrations
uv run python main.py make:handler Sessions
uv run python main.py make:handler EmailVerifications
uv run python main.py make:handler PasswordResets
uv run python main.py make:handler Dashboard
uv run python main.py make:test Registrations
uv run python main.py make:test Sessions
uv run python main.py make:test EmailVerifications
uv run python main.py make:test PasswordResets
uv run python main.py make:test Dashboard
```

`make:migration` lists the migration for you. Replace its contents:

`app/database/migrations/m<time>_create_password_reset_tokens.py`

```python
"""Create the table that holds password reset tokens."""

from __future__ import annotations

from karu.auth import create_password_reset_tokens_table
from karu.migrate import Migration
from karu.schema import Schema


async def up(schema: Schema) -> None:
    """Create the password_reset_tokens table."""
    await create_password_reset_tokens_table(schema)


MIGRATION = Migration(name="m<time>_create_password_reset_tokens", up=up)
```

```bash
uv run python main.py migrate
```

Sessions live in a cookie by default, so they need no table. `SESSION_DRIVER=database` needs `create_sessions_table(schema)` in a migration, and `QUEUE_DRIVER=database` needs `create_queue_tables(schema)`.

## The user model

To verify addresses, `User` needs the three methods of `MustVerifyEmail`. Add them to the class in `app/models/user.py`, and import `now` from `karu.dates`:

```python
class User(orm.Timestamps, Base):
    # ... what is there already ...

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = now()
```

## Routes

In `app/routes/web.py`, replace `_web_routes` and add the three groups. Import `Authenticate`, `RedirectIfAuthenticated` and `RequireVerifiedEmail` from `karu.auth`, `Throttle` from `karu.rate`, and the five new handler modules:

```python
def _web_routes(router: Router) -> None:
    router.fallback(not_found.show)  # in the group, so it has the session and language
    router.get("/", welcome.index).name("home")
    router.post("/greetings", greetings.store).name("greetings.store")
    router.middleware(RedirectIfAuthenticated(redirect_to="/dashboard")).group(_guest_routes)
    router.middleware(Authenticate()).group(_member_routes)


def _guest_routes(router: Router) -> None:
    router.get("/register", registrations.create).name("register")
    router.post("/register", registrations.store).middleware(Throttle(5, 60, prefix="register"))
    router.get("/login", sessions.create).name("login")
    router.post("/login", sessions.store).middleware(Throttle(20, 60))
    router.get("/forgot-password", password_resets.create).name("password.request")
    router.post("/forgot-password", password_resets.store).middleware(
        Throttle(5, 60, prefix="forgot-password")
    )
    router.get("/reset-password/{token}", password_resets.edit).name("password.reset")
    router.post("/reset-password", password_resets.update).middleware(
        Throttle(5, 60, prefix="reset-password")
    )


def _member_routes(router: Router) -> None:
    router.delete("/logout", sessions.destroy).name("logout")
    router.get("/verify-email", email_verifications.create).name("verification.notice")
    router.post("/verify-email", email_verifications.store).middleware(Throttle(3, 60))
    router.get("/verify-email/{id}/{hash}", email_verifications.show).name("verification.verify")
    router.middleware(RequireVerifiedEmail()).group(_verified_routes)


def _verified_routes(router: Router) -> None:
    router.get("/dashboard", dashboard.index).name("dashboard")
```

`Authenticate` sends a guest to `/login` and remembers where they were going. `RequireVerifiedEmail` sends a user who hasn't verified yet to `/verify-email`. Put your own pages for members in `_verified_routes`.

## Sign up

`app/handlers/registrations.py`

```python
"""Signing up, routed in app/routes/web.py."""

from __future__ import annotations

from typing import Annotated

from karu import db, inertia
from karu.db import UniqueViolationError
from karu.hash import PasswordRule
from karu.i18n import gettext as _
from karu.validation import (
    Confirmed,
    Password,
    Unique,
    ValidationError,
    field,
    validate_request,
)
from karu.web import Request, Response, redirect
from pydantic import BaseModel, StringConstraints

from app.actions.send_verification_link import send_verification_link
from app.models import User

type Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=255, pattern=r"^[^@\s]+@[^@\s]+$"
    ),
]


class RegistrationForm(BaseModel):
    """What a visitor sends to sign up."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    email: Email
    password: str
    password_confirmation: str


async def create(request: Request) -> Response:
    """Show the sign-up form."""
    return await inertia.render("Registrations/Create", {}, request=request)


async def store(request: Request) -> Response:
    """Create the account, sign it in and mail the verification link."""
    form = await validate_request(
        request,
        RegistrationForm,
        field("email", Unique(User)),
        field("password", Password(PasswordRule().min(8).max(255)), Confirmed()),
    )
    hashed = await request.app.hasher.make(form.password)
    user = User(name=form.name, email=form.email, password=hashed)
    try:
        async with db.session() as session:
            session.add(user)
    except UniqueViolationError as exc:  # taken since the check above
        raise ValidationError({"email": [_("The email has already been taken.")]}) from exc
    await request.app.session_guard.login(request, user)
    await send_verification_link(user)
    return redirect("/verify-email", status=303)
```

`Unique` compares what the model would store, so the form lowers the address first. The `try` covers two sign-ups with one address at the same moment.

The mail holds a signed link that works for an hour. A function that more than one handler calls goes in `app/actions/`:

`app/actions/send_verification_link.py`

```python
"""Mails a user the link that verifies their address."""

from __future__ import annotations

from karu import require_app
from karu.auth import send_verification_email
from karu.mail import make_verification_sender

from app.models import User


async def send_verification_link(user: User) -> None:
    """Queue the mail with a signed link that works for an hour."""
    app = require_app()
    sender = make_verification_sender(app.mail, queue=True)
    await send_verification_email(app, user, "verification.verify", sender)
```

`resources/js/pages/Registrations/Create.tsx`

```tsx
import { Link, useForm } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const form = useForm({ name: "", email: "", password: "", password_confirmation: "" });

  return (
    <main>
      <h1>{_("Sign up")}</h1>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/register", {
            onFinish: () => form.reset("password", "password_confirmation"),
          });
        }}
      >
        <label>
          {_("Name")}
          <input
            value={form.data.name}
            onChange={(e) => form.setData("name", e.target.value)}
            aria-invalid={Boolean(form.errors.name)}
            aria-describedby="name-error"
          />
        </label>
        {form.errors.name && (
          <p id="name-error" role="alert">
            {form.errors.name.join(" ")}
          </p>
        )}
        <label>
          {_("Email")}
          <input
            type="email"
            value={form.data.email}
            onChange={(e) => form.setData("email", e.target.value)}
            aria-invalid={Boolean(form.errors.email)}
            aria-describedby="email-error"
          />
        </label>
        {form.errors.email && (
          <p id="email-error" role="alert">
            {form.errors.email.join(" ")}
          </p>
        )}
        <label>
          {_("Password")}
          <input
            type="password"
            value={form.data.password}
            onChange={(e) => form.setData("password", e.target.value)}
            aria-invalid={Boolean(form.errors.password)}
            aria-describedby="password-error"
          />
        </label>
        {form.errors.password && (
          <p id="password-error" role="alert">
            {form.errors.password.join(" ")}
          </p>
        )}
        <label>
          {_("Password again")}
          <input
            type="password"
            value={form.data.password_confirmation}
            onChange={(e) => form.setData("password_confirmation", e.target.value)}
          />
        </label>
        <button disabled={form.processing}>{_("Sign up")}</button>
      </form>
      <Link href="/login">{_("Log in")}</Link>
    </main>
  );
}
```

## Log in and out

`app/handlers/sessions.py`

```python
"""Logging in and out, routed in app/routes/web.py."""

from __future__ import annotations

from karu import inertia
from karu.auth import redirect_intended
from karu.i18n import gettext as _
from karu.validation import ValidationError, validate_request
from karu.web import Request, Response, redirect
from pydantic import BaseModel

from app.handlers.registrations import Email


class SessionForm(BaseModel):
    """What a visitor sends to log in."""

    email: Email
    password: str
    remember: bool = False


async def create(request: Request) -> Response:
    """Show the login form."""
    return await inertia.render("Sessions/Create", {}, request=request)


async def store(request: Request) -> Response:
    """Log in, and go where the visitor was heading."""
    form = await validate_request(request, SessionForm)
    user = await request.app.session_guard.attempt_throttled(
        request, form.email, form.password, remember=form.remember
    )
    if user is None:
        raise ValidationError({"email": [_("These credentials do not match our records.")]})
    return redirect_intended(request, "/dashboard")


async def destroy(request: Request) -> Response:
    """Log out."""
    await request.app.session_guard.logout(request)
    return redirect("/", status=303)
```

`attempt_throttled()` counts failed tries for one address from one network, and takes as long for an unknown address as for a wrong password. `redirect_intended(request, fallback)` goes to the page that `Authenticate` turned the visitor away from. Keep the logout a `DELETE` that redirects to an Inertia page.

The login page shows `flash.status`, so tell TypeScript about it:

`resources/js/global.d.ts`

```tsx
// Karu flashes validation errors as Record<string, string[]> (every message per field), not
// Inertia's default first-message strings; tell @inertiajs/core so `form.errors.email` is a
// string[]. Add your shared props here too, e.g. `sharedPageProps: { auth: { user: User | null } }`.
import "@inertiajs/core";

declare module "@inertiajs/core" {
  export interface InertiaConfig {
    errorValueType: string[];
    flashDataType: { status?: string };
  }
}
```

`resources/js/pages/Sessions/Create.tsx`

```tsx
import { Link, useForm, usePage } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const { flash } = usePage();
  const form = useForm({ email: "", password: "", remember: false });

  return (
    <main>
      <h1>{_("Log in")}</h1>
      {flash.status && <p role="status">{flash.status}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/login", { onFinish: () => form.reset("password") });
        }}
      >
        <label>
          {_("Email")}
          <input
            type="email"
            value={form.data.email}
            onChange={(e) => form.setData("email", e.target.value)}
            aria-invalid={Boolean(form.errors.email)}
            aria-describedby="email-error"
          />
        </label>
        {form.errors.email && (
          <p id="email-error" role="alert">
            {form.errors.email.join(" ")}
          </p>
        )}
        <label>
          {_("Password")}
          <input
            type="password"
            value={form.data.password}
            onChange={(e) => form.setData("password", e.target.value)}
          />
        </label>
        <label>
          <input
            type="checkbox"
            checked={form.data.remember}
            onChange={(e) => form.setData("remember", e.target.checked)}
          />
          {_("Remember me")}
        </label>
        <button disabled={form.processing}>{_("Log in")}</button>
      </form>
      <Link href="/forgot-password">{_("Forgot your password?")}</Link>
      <Link href="/register">{_("Sign up")}</Link>
    </main>
  );
}
```

## Verify the email address

`app/handlers/email_verifications.py`

```python
"""Verifying an email address, routed in app/routes/web.py."""

from __future__ import annotations

from karu import inertia
from karu.auth import require_user, verify_email_request
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from app.actions.send_verification_link import send_verification_link
from app.models import User


async def create(request: Request) -> Response:
    """Ask the user to open the link in their mail."""
    if require_user(User).has_verified_email():
        return redirect("/dashboard", status=303)
    return await inertia.render("EmailVerifications/Create", {}, request=request)


async def store(request: Request) -> Response:
    """Mail the link again."""
    user = require_user(User)
    if not user.has_verified_email():
        await send_verification_link(user)
        inertia.flash("status", _("We sent you a new link."), request=request)
    return redirect("/verify-email", status=303)


async def show(request: Request) -> Response:
    """Take the signed link from the mail. A wrong or expired one is a 403."""
    await verify_email_request(request, require_user(User))
    return redirect("/dashboard", status=303)
```

The link only verifies the account that is signed in. Someone who opens it in another browser is asked to log in, and then arrives back at the link. To keep other pages for verified users, put their routes in `_verified_routes`.

`resources/js/pages/EmailVerifications/Create.tsx`

```tsx
import { Link, useForm, usePage } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const { flash } = usePage();
  const form = useForm({});

  return (
    <main>
      <h1>{_("Check your mail")}</h1>
      <p>{_("Open the link we sent you to verify your address.")}</p>
      {flash.status && <p role="status">{flash.status}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/verify-email");
        }}
      >
        <button disabled={form.processing}>{_("Send it again")}</button>
      </form>
      <Link href="/logout" method="delete" as="button">
        {_("Log out")}
      </Link>
    </main>
  );
}
```

`app/handlers/dashboard.py`

```python
"""The first page of a signed-in user, routed in app/routes/web.py."""

from __future__ import annotations

from karu import inertia
from karu.web import Request, Response


async def index(request: Request) -> Response:
    """Show the dashboard. The shared `auth` prop names the user."""
    return await inertia.render("Dashboard/Index", {}, request=request)
```

`resources/js/pages/Dashboard/Index.tsx`

```tsx
import { Link, usePage } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

export default function Index() {
  const { _ } = useI18n();
  const { auth } = usePage<{ auth: { user: { name: string } | null } }>().props;

  return (
    <main>
      <h1>{_("Dashboard")}</h1>
      <p>{auth.user?.name}</p>
      <Link href="/logout" method="delete" as="button">
        {_("Log out")}
      </Link>
    </main>
  );
}
```

## Reset a forgotten password

`app/actions/send_password_reset_link.py`

```python
"""Mails the link that sets a new password."""

from __future__ import annotations

from karu import require_app
from karu.auth import PasswordBroker
from karu.mail import make_password_reset_sender


async def send_password_reset_link(email: str) -> None:
    """Queue the mail, or do nothing for an unknown address or one that just got a link."""
    app = require_app()
    sender = make_password_reset_sender(app.mail, queue=True)
    broker = PasswordBroker(app.db, app.users, app.hasher, on_send_reset=sender)
    await broker.send_reset_link(
        email, lambda token: app.url_for("password.reset", token=token, email=email)
    )
```

`app/actions/reset_password.py`

```python
"""Sets a new password with the token from a reset link."""

from __future__ import annotations

from karu import require_app
from karu.auth import PasswordBroker


async def reset_password(email: str, token: str, password: str) -> bool:
    """Return False for a wrong, used or expired token."""
    app = require_app()
    broker = PasswordBroker(app.db, app.users, app.hasher, events=app.events)
    return await broker.reset(email, token, password)
```

`app/handlers/password_resets.py`

```python
"""Resetting a forgotten password, routed in app/routes/web.py."""

from __future__ import annotations

from karu import inertia
from karu.hash import PasswordRule
from karu.i18n import gettext as _
from karu.validation import Confirmed, Password, ValidationError, field, validate_request
from karu.web import Request, Response, redirect
from pydantic import BaseModel

from app.actions.reset_password import reset_password
from app.actions.send_password_reset_link import send_password_reset_link
from app.handlers.registrations import Email


class PasswordResetRequestForm(BaseModel):
    """Which account to send a link to."""

    email: Email


class PasswordResetForm(BaseModel):
    """The new password, with what the mailed link carries."""

    token: str
    email: Email
    password: str
    password_confirmation: str


async def create(request: Request) -> Response:
    """Show the form that asks for a link."""
    return await inertia.render("PasswordResets/Create", {}, request=request)


async def store(request: Request) -> Response:
    """Mail a link, and answer the same whether or not the address has an account."""
    form = await validate_request(request, PasswordResetRequestForm)
    await send_password_reset_link(form.email)
    message = _("If that address has an account, we sent it a link.")
    inertia.flash("status", message, request=request)
    return redirect("/forgot-password", status=303)


async def edit(request: Request) -> Response:
    """Show the form for the new password."""
    props = {
        "token": request.path_params["token"],
        "email": request.query_params.get("email", ""),
    }
    return await inertia.render("PasswordResets/Edit", props, request=request)


async def update(request: Request) -> Response:
    """Store the new password. This ends every login of the account."""
    form = await validate_request(
        request,
        PasswordResetForm,
        field("password", Password(PasswordRule().min(8).max(255)), Confirmed()),
    )
    if not await reset_password(form.email, form.token, form.password):
        raise ValidationError({"email": [_("This reset link is no longer valid.")]})
    inertia.flash("status", _("Your password is changed. Log in with it."), request=request)
    return redirect("/login", status=303)
```

The answer is the same for an address without an account, and with a queue driver other than `sync` the mail is sent later, so neither the text nor the time tells them apart. A link works once, for an hour, and a new one replaces it. An address gets at most one a minute, whoever asks. A changed password ends every login of the account.

`resources/js/pages/PasswordResets/Create.tsx`

```tsx
import { Link, useForm, usePage } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

export default function Create() {
  const { _ } = useI18n();
  const { flash } = usePage();
  const form = useForm({ email: "" });

  return (
    <main>
      <h1>{_("Forgot your password?")}</h1>
      {flash.status && <p role="status">{flash.status}</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/forgot-password");
        }}
      >
        <label>
          {_("Email")}
          <input
            type="email"
            value={form.data.email}
            onChange={(e) => form.setData("email", e.target.value)}
            aria-invalid={Boolean(form.errors.email)}
            aria-describedby="email-error"
          />
        </label>
        {form.errors.email && (
          <p id="email-error" role="alert">
            {form.errors.email.join(" ")}
          </p>
        )}
        <button disabled={form.processing}>{_("Send me a link")}</button>
      </form>
      <Link href="/login">{_("Log in")}</Link>
    </main>
  );
}
```

`resources/js/pages/PasswordResets/Edit.tsx`

```tsx
import { useForm } from "@inertiajs/react";

import { useI18n } from "../../hooks/useI18n";

type Props = { token: string; email: string };

export default function Edit({ token, email }: Props) {
  const { _ } = useI18n();
  const form = useForm({ token, email, password: "", password_confirmation: "" });

  return (
    <main>
      <h1>{_("Choose a new password")}</h1>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          form.post("/reset-password");
        }}
      >
        {form.errors.email && (
          <p id="email-error" role="alert">
            {form.errors.email.join(" ")}
          </p>
        )}
        <label>
          {_("Password")}
          <input
            type="password"
            value={form.data.password}
            onChange={(e) => form.setData("password", e.target.value)}
            aria-invalid={Boolean(form.errors.password)}
            aria-describedby="password-error"
          />
        </label>
        {form.errors.password && (
          <p id="password-error" role="alert">
            {form.errors.password.join(" ")}
          </p>
        )}
        <label>
          {_("Password again")}
          <input
            type="password"
            value={form.data.password_confirmation}
            onChange={(e) => form.setData("password_confirmation", e.target.value)}
          />
        </label>
        <button disabled={form.processing}>{_("Change password")}</button>
      </form>
    </main>
  );
}
```

## Tests

`tests/feature/test_registrations.py`

```python
"""Feature tests for signing up."""

from __future__ import annotations

from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory

FORM = {
    "name": "Ada",
    "email": "Ada@Example.com",
    "password": "correct horse",
    "password_confirmation": "correct horse",
}


async def test_signing_up_logs_in_and_mails_a_link(client: TestClient) -> None:
    async with client.refresh_database():
        (await client.get("/register")).assert_ok().assert_inertia("Registrations/Create")
        with client.fake_mail() as mail, client.without_csrf():
            (await client.post("/register", data=FORM)).assert_redirect("/verify-email")
        mail.assert_queued_to("ada@example.com")


async def test_refuses_a_taken_address_and_a_mistyped_password(client: TestClient) -> None:
    async with client.refresh_database():
        await UserFactory().create(email="ada@example.com")
        form = FORM | {"password_confirmation": "something else"}
        with client.without_csrf():
            refused = await client.post_json("/register", form)
        refused.assert_validation_errors(["email", "password"])
```

`tests/feature/test_sessions.py`

```python
"""Feature tests for logging in and out."""

from __future__ import annotations

from karu import require_app
from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory


async def test_logs_in_and_out(client: TestClient) -> None:
    async with client.refresh_database():
        hashed = await require_app().hasher.make("correct horse")
        await UserFactory().create(email="ada@example.com", password=hashed)
        with client.without_csrf():
            wrong = await client.post_json(
                "/login", {"email": "ada@example.com", "password": "wrong"}
            )
            wrong.assert_validation_errors(["email"])
            form = {"email": "ada@example.com", "password": "correct horse"}
            (await client.post("/login", data=form)).assert_redirect("/dashboard")
            (await client.delete("/logout")).assert_redirect("/")
        (await client.get("/dashboard")).assert_unauthorized()
```

`tests/feature/test_email_verifications.py`

```python
"""Feature tests for verifying an email address."""

from __future__ import annotations

from karu import require_app
from karu.auth import signed_verification_url
from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory


async def test_the_dashboard_opens_after_the_link(client: TestClient) -> None:
    async with client.refresh_database():
        user = await UserFactory().create()
        client.acting_as(user)
        (await client.get("/dashboard")).assert_forbidden()
        link = signed_verification_url(require_app(), user, "verification.verify")
        (await client.get(link)).assert_redirect("/dashboard")
        (await client.get("/dashboard")).assert_ok().assert_inertia("Dashboard/Index")


async def test_a_changed_link_is_refused(client: TestClient) -> None:
    async with client.refresh_database():
        user = await UserFactory().create()
        client.acting_as(user)
        link = signed_verification_url(require_app(), user, "verification.verify")
        (await client.get(link + "0")).assert_forbidden()


async def test_the_link_can_be_sent_again(client: TestClient) -> None:
    async with client.refresh_database():
        user = await UserFactory().create()
        client.acting_as(user)
        with client.fake_mail() as mail, client.without_csrf():
            (await client.post("/verify-email")).assert_redirect("/verify-email")
        mail.assert_queued_to(user.email)
```

`tests/feature/test_password_resets.py`

```python
"""Feature tests for resetting a password."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from karu.mail import Message
from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory


async def test_the_mailed_link_changes_the_password(client: TestClient) -> None:
    async with client.refresh_database():
        user = await UserFactory().create()
        with client.fake_mail() as mail, client.without_csrf():
            await client.post("/forgot-password", data={"email": user.email})
            await client.post("/forgot-password", data={"email": user.email})  # too soon: no mail
            [message] = mail.queued_messages()
            assert isinstance(message, Message)
            url = re.search(r"http\S+", message.text or "")
            assert url is not None
            link = urlsplit(url.group())
            (await client.get(f"{link.path}?{link.query}")).assert_inertia("PasswordResets/Edit")
            form = {
                "token": link.path.rsplit("/", 1)[1],
                "email": parse_qs(link.query)["email"][0],
                "password": "a new password",
                "password_confirmation": "a new password",
            }
            (await client.post("/reset-password", data=form)).assert_redirect("/login")
            used = await client.post_json("/reset-password", form)
            used.assert_validation_errors(["email"])


async def test_an_unknown_address_gets_the_same_answer_and_no_mail(client: TestClient) -> None:
    async with client.refresh_database():
        with client.fake_mail() as mail, client.without_csrf():
            sent = await client.post("/forgot-password", data={"email": "no@example.com"})
        sent.assert_redirect("/forgot-password")
        mail.assert_nothing_outgoing()
```

`tests/feature/test_dashboard.py`

```python
"""Feature tests for the dashboard."""

from __future__ import annotations

from karu.testing import TestClient


async def test_guests_are_turned_away(client: TestClient) -> None:
    (await client.get("/dashboard")).assert_unauthorized()
    (await client.get("/dashboard", headers={"Accept": "text/html"})).assert_redirect("/login")
```

## Try it

```bash
uv run pytest && pnpm run types:check && pnpm run build
uv run python main.py serve
```

With `APP_ENV=local` and the default `MAIL_MAILER=log`, the text of each mail, with its link, is printed where `serve` runs. Open `/register` and follow the link. Set `APP_URL` to the address you browse, such as `http://localhost:8000`, or the link leads to a host where you aren't logged in.

The default `QUEUE_DRIVER=sync` sends a queued mail during the request. A mail server that fails then fails the request too: a new account exists and is signed in, and the user can ask for the link again. In production, use another queue driver and run `queue:work`, and see [Mail](integrations-and-io.md#mail-karumail) for SMTP.
