"""First-run setup wizard and ``admin:setup`` command."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from admin_app import PASSWORD, Browser, User, app_options
from karu import db, orm
from karu.auth import ModelUsers
from karu.migrate import Migration
from karu.schema import Blueprint, Schema
from karu.testing.web import TestResponse
from sqlalchemy import select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu_admin import AdminPackage, anyone
from karu_admin.access import members
from karu_admin.models import AdminChange, AdminSetup
from karu_admin.setup import SetupClosedError, complete_setup_new_user


def _csrf(html: str) -> str:
    match = re.search(r'name="_token" value="([^"]+)"', html)
    assert match is not None
    return match[1]


def _extract_path_and_query(output: str) -> str:
    match = re.search(r"https?://\S+", output)
    assert match is not None, output
    parsed = urlsplit(match[0])
    return f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path


async def _setup_link(client: Browser) -> str:
    done = await client.command().run("admin:setup")
    done.assert_success()
    return _extract_path_and_query(done.output)


async def _open_setup_form(client: Browser, path: str = "/admin/setup") -> tuple[str, TestResponse]:
    """Run ``admin:setup``, open the signed link (verifying 303 strip), and return the form page."""
    link = await _setup_link(client)
    (await client.get(link)).assert_status(303).assert_redirect(path)
    return link, (await client.get(path)).assert_ok()


async def test_fresh_app_redirects_to_locked_setup_page(client: Browser) -> None:
    (await client.get("/admin")).assert_redirect("/admin/login")
    (await client.get("/admin/login")).assert_redirect("/admin/setup")
    page = (await client.get("/admin/setup")).assert_ok()
    page.assert_see_text("Set up the admin panel").assert_see("karu admin:setup")
    page.assert_dont_see("<form")
    page.assert_header("cache-control", "no-store").assert_header("x-frame-options", "DENY")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert "<script" not in page.text.lower()


async def test_unmigrated_app_shows_not_ready_checklist_and_refuses_command() -> None:
    async with Browser(app_options()) as client:
        (await client.get("/admin")).assert_redirect("/admin/login")
        (await client.get("/admin/login")).assert_redirect("/admin/setup")
        page = (await client.get("/admin/setup")).assert_ok()
        page.assert_see_text("Before the first admin can be created")
        page.assert_see("karu migrate")
        page.assert_dont_see("<form")
        (await client.post("/admin/setup", data={"email": "ada@example.com"})).assert_forbidden()

        done = await client.command().run("admin:setup")
        assert done.exit_code == 1
        assert "migrate" in done.output.lower()


async def test_unmigrated_database_session_driver_shows_checklist_without_500() -> None:
    async with Browser(app_options(SESSION_DRIVER="database")) as client:
        (await client.get("/admin")).assert_redirect("/admin/login")
        (await client.get("/admin/login")).assert_redirect("/admin/setup")
        page = (await client.get("/admin/setup")).assert_ok()
        page.assert_see_text("Before the first admin can be created").assert_see("karu migrate")


async def test_missing_or_whitespace_app_key_shows_checklist_and_refuses_command() -> None:
    for raw_key in ("", "   "):
        options = app_options(APP_KEY=raw_key)
        async with Browser(options) as client, client.refresh_database():
            (await client.get("/admin")).assert_redirect("/admin/login")
            (await client.get("/admin/login")).assert_redirect("/admin/setup")
            page = (await client.get("/admin/setup")).assert_ok()
            page.assert_see_text("Before the first admin can be created")
            page.assert_see('<li class="todo">')
            page.assert_see_text("APP_KEY is set")
            page.assert_see("karu key:generate")
            (
                await client.post("/admin/setup", data={"email": "ada@example.com"})
            ).assert_forbidden()

            done = await client.command().run("admin:setup")
            assert done.exit_code == 1
            assert "APP_KEY" in done.output


async def test_custom_can_enter_disables_setup_wizard() -> None:
    options = app_options(AdminPackage(can_enter=anyone))
    async with Browser(options) as client, client.refresh_database():
        (await client.get("/admin/login")).assert_ok().assert_see('action="/admin/login"')
        (await client.get("/admin/setup")).assert_not_found()
        done = await client.command().run("admin:setup")
        assert done.exit_code == 1
        assert "can_enter" in done.output


async def test_unsigned_tampered_permanent_and_expired_links_are_refused(client: Browser) -> None:
    # Unauthenticated POST without CSRF gets 419; with CSRF but without link grant gets 403.
    (await client.post("/admin/setup", data={"email": "ada@example.com"})).assert_status(419)
    with client.without_csrf():
        (await client.post("/admin/setup", data={"email": "ada@example.com"})).assert_forbidden()

    # Permanent signed URL (no expires) is refused.
    permanent = urlsplit(client.app.urls.signed_route("admin.setup"))
    (await client.get(f"{permanent.path}?{permanent.query}")).assert_forbidden()

    # Valid link strips query string via 303 and grants access; tampered link clears the grant.
    link, form = await _open_setup_form(client)
    form.assert_see_text("Create the first admin")
    tampered = link[:-1] + ("0" if link[-1] != "0" else "1")
    (await client.get(tampered)).assert_forbidden().assert_see_text("invalid or has expired")
    (await client.get("/admin/setup")).assert_ok().assert_dont_see("<form")

    # Expired link and expired session grant are refused at the exact 30-minute boundary.
    fresh, form2 = await _open_setup_form(client)
    form2.assert_see_text("Create the first admin")
    client.travel(30 * 60)
    (await client.get(fresh)).assert_forbidden().assert_see_text("invalid or has expired")
    with client.without_csrf():
        (await client.post("/admin/setup", data={"email": "ada@example.com"})).assert_forbidden()


async def test_create_first_admin_end_to_end_and_permanently_closes_setup(client: Browser) -> None:
    link, page = await _open_setup_form(client)
    page.assert_see_text("Create the first admin").assert_see('name="field_name"')
    token = _csrf(page.text)

    # Validation errors re-render 422 inline without echoing passwords, keeping setup grant valid.
    bad = await client.post(
        "/admin/setup",
        data={
            "_token": token,
            "mode": "create",
            "field_name": "",
            "email": "not-an-email",
            "password": "short",
            "password_confirmation": "other",
        },
    )
    bad.assert_status(422)
    bad.assert_see_text("Name is required.")
    bad.assert_see_text("Enter a valid email address.")
    bad.assert_see_text("at least 8 characters")
    bad.assert_dont_see('value="short"')

    mismatch = await client.post(
        "/admin/setup",
        data={
            "_token": _csrf(bad.text),
            "mode": "create",
            "field_name": "Ada Lovelace",
            "email": "Ada@Example.com",
            "password": PASSWORD,
            "password_confirmation": "different password",
        },
    )
    mismatch.assert_status(422).assert_see_text("The passwords are not the same.")

    # Successful submission creates the account, grants admin, signs in, and redirects to dashboard.
    done = await client.post(
        "/admin/setup",
        data={
            "_token": _csrf(mismatch.text),
            "mode": "create",
            "field_name": "Ada Lovelace",
            "email": "Ada@Example.com",
            "password": PASSWORD,
            "password_confirmation": PASSWORD,
            "remember": "1",
        },
    )
    done.assert_redirect("/admin")

    dashboard = (await client.get("/admin")).assert_ok()
    dashboard.assert_see_text("Overview")
    dashboard.assert_see_text("Setup is complete. You are signed in as the first admin.")

    async with db.session() as session:
        users_found = list(await session.scalars(select(User)))
        assert len(users_found) == 1
        assert users_found[0].name == "Ada Lovelace"
        assert users_found[0].email == "ada@example.com"
        assert users_found[0].password != PASSWORD
        assert users_found[0].remember_token_hash is not None
        setup_row = await session.get(AdminSetup, "primary")
        assert setup_row is not None
        assert setup_row.email == "ada@example.com"
        changes = list(await session.scalars(select(AdminChange)))
        assert [c.action for c in changes] == ["member.setup"]

    assert [m.email for m in await members()] == ["ada@example.com"]

    # Setup is now permanently closed: GET, old link, POST, and CLI all refuse.
    (await client.get("/admin/setup")).assert_not_found()
    (await client.get(link)).assert_not_found()
    with client.without_csrf():
        (await client.post("/admin/setup", data={"mode": "create"})).assert_not_found()
    cmd = await client.command().run("admin:setup")
    assert cmd.exit_code == 1
    assert "already complete" in cmd.output.lower()

    # Even after revoking the only admin, setup does NOT reopen.
    (await client.command().run("admin:revoke", "ada@example.com")).assert_success()
    assert await members() == []
    (await client.get("/admin/setup")).assert_not_found()
    assert (await client.command().run("admin:setup")).exit_code == 1


async def test_existing_account_flow_and_password_throttling(client: Browser) -> None:
    password_hash = await client.app.hasher.make(PASSWORD)
    async with db.session() as session:
        session.add(User(name="Ada", email="ada@example.com", password=password_hash))

    _link, page = await _open_setup_form(client)

    # Trying to create with an existing email switches cleanly to the existing-account screen.
    switched = await client.post(
        "/admin/setup",
        data={
            "_token": _csrf(page.text),
            "mode": "create",
            "field_name": "Ada",
            "email": "ada@example.com",
            "password": PASSWORD,
            "password_confirmation": PASSWORD,
        },
    )
    switched.assert_status(422)
    switched.assert_see_text("Use an existing account")
    switched.assert_see_text("ada@example.com already has an account.")

    # Wrong passwords are refused and throttled after 5 attempts.
    token = _csrf(switched.text)
    for _ in range(5):
        wrong = await client.post(
            "/admin/setup",
            data={
                "_token": token,
                "mode": "existing",
                "email": "ada@example.com",
                "password": "wrong password",
            },
        )
        wrong.assert_status(422).assert_see_text("These credentials don't match an account.")
        token = _csrf(wrong.text)

    throttled = await client.post(
        "/admin/setup",
        data={
            "_token": token,
            "mode": "existing",
            "email": "ada@example.com",
            "password": PASSWORD,
        },
    )
    throttled.assert_status(429).assert_see_text("Too many attempts.")
    assert "retry-after" in throttled.headers

    # Travel past throttle window, then claim setup with the real password.
    client.travel(61)
    ok = await client.post(
        "/admin/setup",
        data={
            "_token": _csrf(throttled.text),
            "mode": "existing",
            "email": "ada@example.com",
            "password": PASSWORD,
        },
    )
    ok.assert_redirect("/admin")
    (await client.get("/admin")).assert_ok().assert_see_text("Overview")
    (await client.get("/admin/setup")).assert_not_found()


async def test_switching_to_existing_account_via_link_works_within_session(client: Browser) -> None:
    _link, page = await _open_setup_form(client)
    page.assert_see_text("Create the first admin")
    existing = (await client.get("/admin/setup?mode=existing")).assert_ok()
    existing.assert_see_text("Use an existing account")
    existing.assert_see_text("Create a new account instead")


async def test_grant_command_closes_setup_permanently(client: Browser) -> None:
    password_hash = await client.app.hasher.make(PASSWORD)
    async with db.session() as session:
        session.add(User(name="Ada", email="ada@example.com", password=password_hash))

    (await client.command().run("admin:grant", "ada@example.com")).assert_success()
    (await client.get("/admin/setup")).assert_not_found()
    (await client.command().run("admin:revoke", "ada@example.com")).assert_success()
    (await client.get("/admin/setup")).assert_not_found()
    assert (await client.command().run("admin:setup")).exit_code == 1


class _VerifiedBase(orm.Model, DeclarativeBase):
    pass


class _VerifiedStaffUser(_VerifiedBase):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    is_staff: Mapped[bool]
    email_verified_at: Mapped[datetime | None] = mapped_column(orm.UtcDateTime, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = datetime.now(UTC)


async def test_setup_handles_required_bool_fields_and_verifies_email() -> None:
    async def add_columns(schema: Schema) -> None:
        def alter(t: Blueprint) -> None:
            t.boolean("is_staff").default(False)
            t.timestamp_tz("email_verified_at").nullable()

        await schema.alter("users", alter)

    options = replace(
        app_options(
            AdminPackage(can_operate=anyone),
            Migration(name="m2_staff_verified", up=add_columns),
        ),
        users=ModelUsers(_VerifiedStaffUser),
    )
    async with Browser(options) as client, client.refresh_database():
        _link, page = await _open_setup_form(client)
        page.assert_see('name="field_is_staff"')
        page.assert_dont_see('name="remember"')
        done = await client.post(
            "/admin/setup",
            data={
                "_token": _csrf(page.text),
                "mode": "create",
                "field_name": "Grace",
                "field_is_staff": "1",
                "email": "grace@example.com",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
            },
        )
        done.assert_redirect("/admin")
        async with db.session() as session:
            grace = await session.scalar(select(_VerifiedStaffUser))
            assert grace is not None
            assert grace.is_staff is True
            assert grace.has_verified_email() is True
        history = (await client.get("/admin/history")).assert_ok()
        history.assert_see_text("Completed initial setup")


class _UnsupportedBase(orm.Model, DeclarativeBase):
    pass


class _NumberedUser(_UnsupportedBase):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    badge_number: Mapped[int]

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


class _HiddenFieldBase(orm.Model, DeclarativeBase):
    pass


class _SecretTokenUser(_HiddenFieldBase):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    api_token: Mapped[str] = mapped_column(info=orm.HIDDEN)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


async def test_unsupported_user_model_offers_existing_account_only() -> None:
    async def add_badge(schema: Schema) -> None:
        await schema.alter("users", lambda t: t.integer("badge_number").default(0))

    options = replace(
        app_options(AdminPackage(), Migration(name="m2_badge", up=add_badge)),
        users=ModelUsers(_NumberedUser),
    )
    async with Browser(options) as client, client.refresh_database():
        password_hash = await client.app.hasher.make(PASSWORD)
        async with db.session() as session:
            session.add(
                _NumberedUser(
                    name="Ada", email="ada@example.com", password=password_hash, badge_number=7
                )
            )
        _link, page = await _open_setup_form(client)
        page.assert_see_text("Use an existing account")
        page.assert_see_text("badge_number")
        page.assert_dont_see("Create a new account instead")
        done = await client.post(
            "/admin/setup",
            data={
                "_token": _csrf(page.text),
                "mode": "existing",
                "email": "ada@example.com",
                "password": PASSWORD,
            },
        )
        done.assert_redirect("/admin")
        (await client.get("/admin")).assert_ok()


async def test_hidden_required_user_columns_are_never_rendered_or_prompted() -> None:
    async def add_token(schema: Schema) -> None:
        await schema.alter("users", lambda t: t.string("api_token").default(""))

    options = replace(
        app_options(AdminPackage(), Migration(name="m2_api_token", up=add_token)),
        users=ModelUsers(_SecretTokenUser),
    )
    async with Browser(options) as client, client.refresh_database():
        _link, page = await _open_setup_form(client)
        page.assert_see_text("Use an existing account")
        page.assert_see_text("api_token")
        page.assert_dont_see('name="field_api_token"')

        done = await client.command().run("admin:grant", "ada@example.com")
        assert done.exit_code == 1
        assert "also needs api_token" in " ".join(done.output.split())


async def test_concurrent_setup_claims_create_only_one_admin(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'race.db'}"
    async with Browser(app_options(DB_URL=db_url)) as client:
        await client.app.migrator().run()
        users = client.app.users
        assert isinstance(users, ModelUsers)
        password_hash = await client.app.hasher.make(PASSWORD)

        async def attempt(name: str, email: str) -> str:
            async with client.app.scope():
                try:
                    await complete_setup_new_user(users, email, password_hash, {"name": name})
                except SetupClosedError:
                    return "closed"
                return "won"

        results = await asyncio.gather(
            attempt("Ada", "ada@example.com"),
            attempt("Grace", "grace@example.com"),
        )
        assert sorted(results) == ["closed", "won"]

        async with client.app.scope(), db.session() as session:
            all_users = list(await session.scalars(select(User)))
            assert len(all_users) == 1
            assert len(await members()) == 1


async def test_setup_works_under_custom_path_and_spanish_locale() -> None:
    from dataclasses import replace

    options = replace(
        app_options(AdminPackage(path="/ops")),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, locale="es")),
    )
    async with Browser(options) as client, client.refresh_database():
        (await client.get("/ops/login")).assert_redirect("/ops/setup")
        locked = (await client.get("/ops/setup")).assert_ok()
        locked.assert_see_text("Configurar el panel de administración")
        link, form = await _open_setup_form(client, path="/ops/setup")
        assert link.startswith("/ops/setup?")
        form.assert_see_text("Crear el primer administrador")
        done = await client.post(
            "/ops/setup",
            data={
                "_token": _csrf(form.text),
                "mode": "create",
                "field_name": "Ada",
                "email": "ada@example.com",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
            },
        )
        done.assert_redirect("/ops")
        (await client.get("/ops")).assert_ok()
        (await client.get("/ops/setup")).assert_not_found()


async def test_setup_link_rotates_and_destroys_preexisting_session_id() -> None:
    from karu.session import MemorySessionStore, StartSession

    store = MemorySessionStore()
    options = app_options(AdminPackage(session=StartSession(store)))
    async with Browser(options) as client, client.refresh_database():
        # Attacker plants a server-issued session cookie before the operator clicks the link.
        pre = (await client.get("/admin/setup")).assert_ok()
        pre.assert_dont_see("<form")
        planted = client.cookies.get("karu_session")
        assert planted is not None

        # Operator opens the signed link with the planted cookie; session ID must rotate.
        link = await _setup_link(client)
        (await client.get(link)).assert_status(303).assert_redirect("/admin/setup")
        rotated = client.cookies.get("karu_session")
        assert rotated is not None and rotated != planted
        (await client.get("/admin/setup")).assert_ok().assert_see_text("Create the first admin")

        # Replaying the planted pre-elevation cookie gets neither the form nor POST access.
        client.clear_cookies()
        client.set_cookie("karu_session", planted)
        (await client.get("/admin/setup")).assert_ok().assert_dont_see("<form")
        with client.without_csrf():
            (await client.post("/admin/setup", data={"mode": "create"})).assert_forbidden()


async def test_bcrypt_password_over_72_bytes_returns_422_and_cli_error() -> None:
    from dataclasses import replace

    options = replace(
        app_options(),
        configure=lambda cfg, _: replace(cfg, hashing=replace(cfg.hashing, driver="bcrypt")),
    )
    long_password = "a" * 73
    async with Browser(options) as client, client.refresh_database():
        _link, page = await _open_setup_form(client)
        too_long = await client.post(
            "/admin/setup",
            data={
                "_token": _csrf(page.text),
                "mode": "create",
                "field_name": "Ada",
                "email": "ada@example.com",
                "password": long_password,
                "password_confirmation": long_password,
            },
        )
        too_long.assert_status(422).assert_see_text("72")

        done = (
            await client.command()
            .answer("y", "Ada", long_password, long_password)
            .run("admin:grant", "ada@example.com")
        )
        assert done.exit_code == 1
        assert "72" in done.output


async def test_operational_db_error_during_setup_is_not_swallowed_as_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from karu.db import ConnectionLostError

    from karu_admin.handlers import setups as setups_handler

    async def fail(*_args: object, **_kwargs: object) -> object:
        raise ConnectionLostError("database connection lost")

    monkeypatch.setattr(setups_handler, "complete_setup_new_user", fail)
    async with Browser(app_options()) as client, client.refresh_database():
        _link, page = await _open_setup_form(client)
        response = await client.post(
            "/admin/setup",
            data={
                "_token": _csrf(page.text),
                "mode": "create",
                "field_name": "Ada",
                "email": "ada@example.com",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
            },
        )
        response.assert_status(500)


class _NamedSecretBase(orm.Model, DeclarativeBase):
    pass


class _NamedSecretUser(_NamedSecretBase):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN)
    secret_code: Mapped[str]

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return None

    def set_remember_token(self, token: str | None) -> None:
        del token


async def test_secret_named_required_user_column_without_hidden_marker_is_excluded() -> None:
    async def add_secret(schema: Schema) -> None:
        await schema.alter("users", lambda t: t.string("secret_code").default(""))

    options = replace(
        app_options(AdminPackage(), Migration(name="m2_secret_code", up=add_secret)),
        users=ModelUsers(_NamedSecretUser),
    )
    async with Browser(options) as client, client.refresh_database():
        _link, page = await _open_setup_form(client)
        page.assert_see_text("Use an existing account")
        page.assert_see_text("secret_code")
        page.assert_dont_see('name="field_secret_code"')
