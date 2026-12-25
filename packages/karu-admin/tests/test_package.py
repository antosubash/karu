"""The package's shape, and what an app needs for it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from admin_app import Browser, app_options
from karu import App, Options, StartupError
from karu.config import read_testing_env
from karu.testing import assert_translations_complete
from karu.testing.contracts import contract_package

import karu_admin
from karu_admin import AdminPackage

SOURCE = Path(karu_admin.__file__).parent


async def test_the_package_follows_the_standard() -> None:
    await contract_package(AdminPackage())


def test_every_text_is_translated() -> None:
    options = Options(
        env=read_testing_env(),
        base_path=SOURCE,
        locales_path=str(SOURCE / "locales"),
        views_path=str(SOURCE / "views"),
    )
    assert_translations_complete(App(options))


async def test_an_app_without_users_does_not_start() -> None:
    with pytest.raises(StartupError, match="AdminPackage needs to know the app's users"):
        async with Browser(replace(app_options(), users=None)):
            pass


async def test_every_page_but_the_sign_in_asks_who_is_there() -> None:
    """A new page can't be left open by mistake."""
    async with Browser(app_options()) as client:
        pages = [entry for entry in client.app.route_entries() if entry.name.startswith("admin.")]
        assert len(pages) >= 4
        for page in pages:
            if page.name in ("admin.login", "admin.login.store", "admin.logout"):
                continue
            names = page.middleware_names
            assert names.index("Authenticate") < names.index("RequireAccess"), page.name


async def test_the_panel_can_have_another_address() -> None:
    async with Browser(app_options(AdminPackage(path="/back/office/"))) as client:
        (await client.get("/back/office")).assert_redirect("/back/office/login")
        (await client.get("/back/office/login")).assert_see('action="/back/office/login"')
        (await client.get("/admin")).assert_not_found()
