"""The feature flags, and switching them."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from admin_app import Browser, app_options, signed_in
from karu import feature
from karu.feature import Rollout, features_migration

from karu_admin import AdminPackage, anyone
from karu_admin.rules import no_one

PAGE = "/admin/features"
FLAGS = {
    "new/checkout": lambda _user: False,
    "redesign": Rollout(12.5),
    "search": True,
    "search_api_key": False,
}


@asynccontextmanager
async def _open(
    can_operate: Any = anyone, url: str = "sqlite+aiosqlite:///:memory:", store: str = "database"
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = app_options(panel, features_migration(), DB_URL=url, FEATURE_STORE=store)
    options = dataclasses.replace(options, features=FLAGS)
    async with signed_in(options) as client:
        yield client


async def _active(client: Browser, name: str, scope: object = None) -> bool:
    async with client.app.scope():  # a new one, which remembers no earlier answer
        return await feature.active(name, scope=scope)


async def test_a_flag_is_switched_for_everyone(database: str) -> None:
    async with _open(url=database) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        page = (await client.get(PAGE)).assert_ok().assert_see("new/checkout")
        page.assert_see("The app decides for each user").assert_see("On for 12.5%")
        page.assert_dont_see("Use the app").assert_dont_see("FEATURE_STORE")
        flag = f"{PAGE}/new%252Fcheckout"
        assert not await _active(client, "new/checkout", 1)

        page.assert_see(f'action="{flag}/on"')
        (await client.post(f"{flag}/on")).assert_redirect(PAGE)
        page = (await client.get(PAGE)).assert_see_text("new/checkout is on for everyone.")
        page.assert_dont_see(f'action="{flag}/on"').assert_see(f'action="{flag}/off"')
        for scope in (None, 1, 2):
            assert await _active(client, "new/checkout", scope)

        (await client.post(f"{flag}/clear")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("The app's own rule decides about new/checkout")
        assert not await _active(client, "new/checkout", 1)

        (await client.post(f"{PAGE}/search/off")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("search is off for everyone.")
        assert not await _active(client, "search", 1)


async def test_flags_that_the_app_does_not_have() -> None:
    async with _open() as client:
        # A name that a random token on the page can't hold by chance, as "old" could.
        await feature.activate("retired-flag", scope=1)
        await feature.override("redesign", {"plan": "pro", "api_token": "t0ps3cret"})
        page = (await client.get(PAGE)).assert_ok().assert_dont_see("retired-flag")
        page.assert_see("pro").assert_dont_see("t0ps3cret")
        await feature.override("redesign", "https://svc:t0ps3cret@search.example")
        page = (await client.get(PAGE)).assert_see("search.example").assert_dont_see("t0ps3cret")
        await feature.override("search_api_key", "t0ps3cret")
        (await client.get(PAGE)).assert_see("search_api_key").assert_dont_see("t0ps3cret")
        for action in ("on", "off", "clear"):
            (await client.post(f"{PAGE}/retired-flag/{action}")).assert_not_found()


async def test_who_sees_flags_and_where_they_are_saved() -> None:
    async with _open(store="memory") as client:
        page = (await client.get(PAGE)).assert_ok()
        page.assert_see("FEATURE_STORE=database")
        page.assert_see('<p class="notice" role="note">')
        page.assert_see('<th scope="col">Change</th>')
    async with _open(can_operate=no_one) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_forbidden()
        (await client.post(f"{PAGE}/search/off")).assert_forbidden()
        assert await _active(client, "search")
