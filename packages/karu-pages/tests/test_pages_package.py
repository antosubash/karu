"""Package contract, translation coverage, route protection, and standard compliance tests."""

from __future__ import annotations

import importlib.util
import inspect
import pkgutil
import re
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import pytest
from babel.messages import pofile
from karu import App, Options, SecretStr, StartupError
from karu.config import read_testing_env
from karu.schedule import Schedule
from karu.testing import assert_translations_complete
from karu.testing.contracts import contract_package
from markupsafe import Markup
from pages_app import Browser, app_options, create_user, sign_in

import karu_pages
import karu_pages.handlers as handlers_pkg
from karu_pages import BlockContext, Component, PagesPackage, Prop, anyone
from karu_pages.mounts import safe_json
from karu_pages.package import _register_schedule

SOURCE = Path(karu_pages.__file__).parent
STANDARD_HANDLER_VERBS = frozenset(
    {"index", "create", "store", "show", "edit", "update", "destroy"}
)


async def test_package_follows_karu_standard() -> None:
    await contract_package(PagesPackage())
    await contract_package(PagesPackage(mount_homepage=True))


async def test_an_app_without_users_does_not_start() -> None:
    with pytest.raises(StartupError, match="PagesPackage needs to know the app's users"):
        async with Browser(replace(app_options(), users=None)):
            pass


def test_schedule_registration_is_safe_without_croniter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Apps without the optional karu[schedule] extra do not crash when accessing app.schedule."""
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    schedule = Schedule()
    _register_schedule(schedule)
    assert schedule.tasks == ()


def test_every_text_is_translated() -> None:
    options = Options(
        env=read_testing_env(),
        base_path=SOURCE,
        locales_path=str(SOURCE / "locales"),
        views_path=str(SOURCE / "views"),
    )
    # Arabic has what visitors read; the builder is in English and Spanish.
    assert_translations_complete(App(options), "es")


def test_arabic_messages_name_real_texts_and_keep_their_placeholders() -> None:
    catalogs = {}
    for name in ("es", "ar"):
        with (SOURCE / "locales" / name / "LC_MESSAGES" / "messages.po").open("rb") as po:
            catalogs[name] = pofile.read_po(po)
    known = {message.id for message in catalogs["es"] if message.id}
    for message in catalogs["ar"]:
        if message.id:
            assert message.id in known
            assert set(re.findall(r"{\w+}", str(message.string))) == set(
                re.findall(r"{\w+}", str(message.id))
            )


def test_every_handler_module_uses_only_standard_resource_verbs() -> None:
    """Enforce Karu's resource-handler convention across all handler modules."""
    for module_info in pkgutil.iter_modules(handlers_pkg.__path__):
        mod = import_module(f"karu_pages.handlers.{module_info.name}")
        public_funcs = [
            name
            for name, obj in inspect.getmembers(mod, inspect.isfunction)
            if obj.__module__ == mod.__name__ and not name.startswith("_")
        ]
        assert public_funcs, f"karu_pages.handlers.{module_info.name} defines no public handlers"
        unexpected = set(public_funcs) - STANDARD_HANDLER_VERBS
        assert not unexpected, (
            f"karu_pages.handlers.{module_info.name} defines non-resource verbs: {unexpected}"
        )


async def test_every_private_builder_route_requires_auth_and_access() -> None:
    async with Browser(app_options(PagesPackage(can_edit=anyone))) as client:
        routes = [
            entry
            for entry in client.app.route_entries()
            if entry.name.startswith("pages.")
            and not entry.name.startswith("pages.public.")
            and entry.name not in ("pages.login", "pages.login.store", "pages.logout")
        ]
        assert len(routes) >= 10
        for route in routes:
            names = route.middleware_names
            assert "Authenticate" in names, route.name
            assert "RequireEditorAccess" in names, route.name
            assert names.index("Authenticate") < names.index("RequireEditorAccess"), route.name


async def test_custom_paths_and_disabled_public_routes() -> None:
    pkg = PagesPackage(can_edit=anyone, editor_path="/studio/", public_path=None)
    async with Browser(app_options(pkg)) as client, client.refresh_database():
        (await client.get("/studio")).assert_redirect("/studio/login")
        (await client.get("/builder")).assert_not_found()
        (await client.get("/pages/home")).assert_not_found()


async def test_multiple_startup_problems_are_reported_together() -> None:
    """All package configuration errors are collected into one StartupError."""
    badge = Component(
        type="badge",
        label="Badge",
        render=lambda ctx: Markup("<span>{}</span>").format(ctx.props["text"]),
        props=(Prop("text", "Text", default="New"),),
    )
    bad_pkg = PagesPackage(
        editor_path="/pages",
        public_path="/pages",
        components=(badge, badge),
    )
    with pytest.raises(StartupError) as exc_info:
        App(app_options(bad_pkg))
    messages = " ".join(str(err) for err in exc_info.value.exceptions)
    assert "cannot both be" in messages
    assert "Duplicate custom component" in messages


async def test_include_defaults_false_without_any_components_fails_on_startup() -> None:
    """Fails fast on startup if include_defaults=False and no package adds components."""
    with pytest.raises(StartupError) as exc_info:
        async with Browser(app_options(PagesPackage(include_defaults=False))):
            pass
    assert any("at least one registered component" in str(err) for err in exc_info.value.exceptions)


async def test_duplicate_custom_component_fails_at_startup() -> None:
    badge = Component(
        type="badge",
        label="Badge",
        render=lambda ctx: Markup("<span>{}</span>").format(ctx.props["text"]),
        props=(Prop("text", "Text", default="New"),),
    )
    with pytest.raises(StartupError) as exc_info:
        App(app_options(PagesPackage(components=(badge, badge))))
    assert any("Duplicate custom component" in str(err) for err in exc_info.value.exceptions)


def test_safe_json_refuses_secrets() -> None:
    with pytest.raises(TypeError):
        safe_json({"token": SecretStr("top-secret")})


async def test_builder_renders_spanish_when_app_enables_es() -> None:
    opts = app_options(PagesPackage(can_edit=anyone), APP_LOCALE="en")
    spanish_opts = Options(
        env=opts.env,
        packages=opts.packages,
        users=opts.users,
        migrations=opts.migrations,
        locales_path=str(SOURCE / "locales"),
    )
    async with Browser(spanish_opts) as client, client.refresh_database():
        login = await client.get("/builder/login", headers={"Accept-Language": "es"})
        login.assert_ok().assert_see("Constructor de páginas").assert_see("Iniciar sesión")


async def test_two_apps_in_same_process_are_isolated() -> None:
    """Two apps can register different components and permissions side by side."""

    def _render_alpha(ctx: BlockContext) -> Markup:
        return Markup("<div class='alpha'>{}</div>").format(ctx.props["label"])

    alpha = Component(
        type="alpha-widget",
        label="Alpha",
        props=(Prop("label", "Label", default="A"),),
        render=_render_alpha,
    )
    app_one = app_options(PagesPackage(can_edit=anyone, components=(alpha,)))
    app_two = app_options(PagesPackage(can_edit=lambda u: bool(u.is_editor)))

    async with (
        Browser(app_one) as c1,
        c1.refresh_database(),
        Browser(app_two) as c2,
        c2.refresh_database(),
    ):
        await create_user(c1, email="u1@example.com", is_editor=False)
        await create_user(c2, email="u2@example.com", is_editor=False)

        await sign_in(c1, email="u1@example.com")
        await sign_in(c2, email="u2@example.com")

        (await c1.get("/builder")).assert_ok()
        (await c2.get("/builder")).assert_forbidden()

        csrf = _extract_csrf_from_create((await c1.get("/builder/new")).text)
        created = await c1.post(
            "/builder/new",
            data={"_token": csrf, "title": "Home", "slug": "home", "preset": "blank"},
        )
        created.assert_status(303)
        editor_resp = await c1.get(created.headers["location"])
        editor_resp.assert_see("alpha-widget")


def _extract_csrf_from_create(html: str) -> str:
    marker = 'name="_token" value="'
    start = html.index(marker) + len(marker)
    return html[start : html.index('"', start)]
