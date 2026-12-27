"""Package contract, translation coverage, route protection, and startup validation tests."""

from __future__ import annotations

import importlib.util
import inspect
import pkgutil
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import pytest
from content_app import Browser, app_options
from karu import App, Options, StartupError
from karu.config import read_testing_env
from karu.schedule import Schedule
from karu.testing import assert_translations_complete
from karu.testing.contracts import contract_package
from karu_pages import PagesPackage, no_one

import karu_content
import karu_content.handlers as handlers_pkg
from karu_content import Collection, ContentPackage, Field, anyone
from karu_content.package import _register_schedule

SOURCE = Path(karu_content.__file__).parent
STANDARD_HANDLER_VERBS = frozenset(
    {"index", "create", "store", "show", "edit", "update", "destroy"}
)


async def test_package_follows_karu_standard() -> None:
    await contract_package(ContentPackage())


async def test_an_app_without_users_does_not_start() -> None:
    with pytest.raises(StartupError, match="ContentPackage needs to know the app's users"):
        async with Browser(replace(app_options(), users=None)):
            pass


def test_schedule_registration_is_safe_without_croniter(monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert_translations_complete(App(options))


def test_every_handler_module_uses_only_standard_resource_verbs() -> None:
    for module_info in pkgutil.iter_modules(handlers_pkg.__path__):
        mod = import_module(f"karu_content.handlers.{module_info.name}")
        public_funcs = [
            name
            for name, obj in inspect.getmembers(mod, inspect.isfunction)
            if obj.__module__ == mod.__name__ and not name.startswith("_")
        ]
        assert public_funcs, f"karu_content.handlers.{module_info.name} defines no public handlers"
        unexpected = set(public_funcs) - STANDARD_HANDLER_VERBS
        assert not unexpected, (
            f"karu_content.handlers.{module_info.name} defines non-resource verbs: {unexpected}"
        )


async def test_every_private_studio_route_requires_auth_and_access() -> None:
    async with Browser(app_options(ContentPackage(can_edit=anyone))) as client:
        routes = [
            entry
            for entry in client.app.route_entries()
            if entry.name.startswith("content.")
            and not entry.name.startswith("content.public.")
            and entry.name not in ("content.login", "content.login.store", "content.logout")
        ]
        assert len(routes) >= 15
        for route in routes:
            names = route.middleware_names
            assert "Authenticate" in names, route.name
            assert "RequireContentAccess" in names, route.name
            assert names.index("Authenticate") < names.index("RequireContentAccess"), route.name


def test_startup_collects_all_configuration_problems() -> None:
    bad = ContentPackage(
        editor_path="/",
        per_page=0,
        from_email="not-an-email",
        collections=(
            Collection(
                slug="articles",
                label="Articles",
                path="/articles",
                fields=(Field("bad-name", "Bad", kind="select"),),
            ),
            Collection(slug="articles", label="Articles 2", path="/articles"),
        ),
    )
    with pytest.raises(StartupError) as exc_info:
        App(app_options(bad))
    msg = " ".join(str(err) for err in exc_info.value.exceptions)
    assert "non-root prefix" in msg
    assert "per_page" in msg
    assert "from_email" in msg
    assert "Duplicate Collection slug" in msg
    assert "snake_case" in msg
    assert "needs options" in msg


def test_a_page_builder_listed_after_content_stops_startup() -> None:
    packages = (ContentPackage(), PagesPackage(can_edit=no_one))
    with pytest.raises(StartupError, match="List your PagesPackage before ContentPackage"):
        App(Options(env=read_testing_env({"DB_URL": "sqlite+aiosqlite://"}), packages=packages))


def test_a_page_builder_listed_before_content_starts() -> None:
    packages = (PagesPackage(can_edit=no_one), ContentPackage())
    App(Options(env=read_testing_env({"DB_URL": "sqlite+aiosqlite://"}), packages=packages))
