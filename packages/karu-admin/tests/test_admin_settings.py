"""Runtime settings in the admin panel."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from admin_app import Browser, app_options, signed_in
from karu import settings
from karu.settings import Setting, settings_migration

from karu_admin import AdminPackage, anyone
from karu_admin.rules import no_one

PAGE = "/admin/settings"
CUSTOM_SETTINGS = (
    Setting(key="site.tagline", default="Hello", description="Shown on the homepage."),
    Setting(key="site.theme", default="light", choices=("light", "dark")),
    Setting(key="site.maintenance", default=False),
    Setting(key="site.strict_mode", default=True, choices=(False, True)),
    Setting(key="site.webhook_secret", default="", secret=True),
)


@asynccontextmanager
async def _open(
    can_operate: Any = anyone, url: str = "sqlite+aiosqlite:///:memory:", store: str = "database"
) -> AsyncGenerator[Browser]:
    panel = AdminPackage(can_enter=anyone, can_operate=can_operate)
    options = app_options(panel, settings_migration(), DB_URL=url, SETTINGS_STORE=store)
    options = dataclasses.replace(options, settings=CUSTOM_SETTINGS)
    async with signed_in(options) as client:
        yield client


async def _value(client: Browser, key: str) -> Any:
    async with client.app.scope():
        return await settings.get(key)


async def test_settings_can_be_viewed_edited_and_reset(database: str) -> None:
    async with _open(url=database) as client:
        (await client.get("/admin")).assert_see(f'href="{PAGE}"')
        page = (await client.get(PAGE)).assert_ok()
        page.assert_see("site.tagline").assert_see("Shown on the homepage.")
        page.assert_see("app.name").assert_see("mail.from_address")
        page.assert_dont_see("SETTINGS_STORE=database")

        # Update string setting
        (await client.post(f"{PAGE}/site.tagline", data={"value": "Updated"})).assert_redirect(PAGE)
        page = (await client.get(PAGE)).assert_see_text("Saved Tagline.")
        assert await _value(client, "site.tagline") == "Updated"

        # Update bool setting (checkbox checked -> True, unchecked -> False)
        (await client.post(f"{PAGE}/site.maintenance", data={"value": "true"})).assert_redirect(
            PAGE
        )
        assert await _value(client, "site.maintenance") is True
        (await client.post(f"{PAGE}/site.maintenance", data={})).assert_redirect(PAGE)
        assert await _value(client, "site.maintenance") is False

        # Bool setting with choices submits "False" from <select>
        (await client.post(f"{PAGE}/site.strict_mode", data={"value": "False"})).assert_redirect(
            PAGE
        )
        assert await _value(client, "site.strict_mode") is False

        # Secret setting is stored but never echoed back in HTML
        (
            await client.post(f"{PAGE}/site.webhook_secret", data={"value": "s3cr3t-value"})
        ).assert_redirect(PAGE)
        assert await _value(client, "site.webhook_secret") == "s3cr3t-value"
        (await client.get(PAGE)).assert_dont_see("s3cr3t-value")

        # Invalid choice flashes problem and keeps previous value
        (await client.post(f"{PAGE}/site.theme", data={"value": "neon"})).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see("must be one of")
        assert await _value(client, "site.theme") == "light"

        # Reset returns setting to default
        (await client.post(f"{PAGE}/site.tagline/reset")).assert_redirect(PAGE)
        (await client.get(PAGE)).assert_see_text("Reset Tagline to its default.")
        assert await _value(client, "site.tagline") == "Hello"

        # History records the changes without leaking secret values
        history_page = (await client.get("/admin/history")).assert_ok()
        history_page.assert_see("Changed a runtime setting").assert_see(
            "Reset a runtime setting to its default"
        )
        history_page.assert_dont_see("s3cr3t-value")


async def test_settings_permissions_unknown_keys_and_memory_notice() -> None:
    async with _open(store="memory") as client:
        page = (await client.get(PAGE)).assert_ok()
        page.assert_see("SETTINGS_STORE=database")
        page.assert_see('<p class="notice" role="note">')
        page.assert_see('<th scope="col">Reset</th>')
        (await client.post(f"{PAGE}/does.not.exist", data={"value": "x"})).assert_not_found()
        (await client.post(f"{PAGE}/does.not.exist/reset")).assert_not_found()

    async with _open(can_operate=no_one) as client:
        (await client.get("/admin")).assert_ok().assert_dont_see(f'href="{PAGE}"')
        (await client.get(PAGE)).assert_forbidden()
        (await client.post(f"{PAGE}/site.tagline", data={"value": "nope"})).assert_forbidden()
        assert await _value(client, "site.tagline") == "Hello"
