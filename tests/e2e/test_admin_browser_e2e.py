"""The look of the admin panel, in a real browser."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import karu_contrib.teams
import pytest
from browser_helpers import HEX_COLORS, under_a_notch
from karu_contrib.admin.access import add_member

from app.bootstrap import STARTER_ROOT, create_options
from app.models import Note, User
from karu import App, db
from karu.brand import contrast_ratio
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.testing import live_server

pytestmark = pytest.mark.e2e

PASSWORD = "correct horse battery"


@pytest.fixture
async def panel(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> AsyncGenerator[tuple[str, Any]]:
    """The URL of the starter's panel, and a page of someone who is signed in to it."""
    page, _console_errors, _page_errors = browser_page
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'admin.db'}",
            "SESSION_SECURE_COOKIE": "false",
        },
        root=STARTER_ROOT,
    )
    async with live_server(create_options(env)) as server:
        await server.app.migrator().run()
        await _seed(server.app)
        url = f"{server.url}/admin"
        await page.goto(f"{url}/login")
        await page.fill("#email", "ada@example.com")
        await page.fill("#password", PASSWORD)
        await page.click("button[type=submit]")
        await page.wait_for_url(url)
        yield url, page


async def _seed(app: App) -> None:
    """Add an admin, a note with a text and one without."""
    async with app.scope():
        password = await app.hasher.make(PASSWORD)
        async with db.session() as session:
            session.add(ada := User(name="Ada", email="ada@example.com", password=password))
            session.add_all([Note(title="First", body="A body"), Note(title="Second")])
        assert app.users is not None
        await add_member(app.users, ada, ada.email)


async def test_a_table_lines_up_with_its_headings(panel: tuple[str, Any]) -> None:
    url, page = panel
    await page.set_viewport_size({"width": 1100, "height": 700})
    await page.goto(f"{url}/data/notes")
    starts = "cells => cells.map(cell => Math.round(cell.getBoundingClientRect().x))"
    headings = await page.locator("thead th").evaluate_all(starts)
    assert len(set(headings)) == len(headings) > 2
    assert await page.locator("tbody tr:first-child td").evaluate_all(starts) == headings


async def test_a_phone_gets_margins_and_short_rows(panel: tuple[str, Any]) -> None:
    url, page = panel
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(f"{url}/data/notes")

    width = await page.evaluate("document.documentElement.scrollWidth")
    assert width == 390
    more = await page.locator(".bar").get_by_role("button", name="More").bounding_box()
    assert more["height"] >= 44
    for selector in ("h1", ".rows"):
        box = await page.locator(selector).first.bounding_box()
        assert box["x"] >= 16
        assert box["x"] + box["width"] <= 390 - 16

    row = page.locator("tbody tr").filter(has_text="Second")
    assert await row.get_by_role("link").first.is_visible()
    box = await row.bounding_box()
    assert box["height"] >= 44
    assert await row.locator(".empty").count() == 1
    assert not await row.locator(".empty").is_visible()
    # The whole row opens the record.
    await page.mouse.click(box["x"] + box["width"] - 8, box["y"] + box["height"] - 8)
    await page.wait_for_url(f"{url}/data/notes/show/*")


async def test_the_edit_form_shows_its_fields(panel: tuple[str, Any]) -> None:
    url, page = panel
    await page.goto(f"{url}/data/notes")
    await page.get_by_role("link", name="New Note").click()
    field = page.locator("#field-title")
    assert await field.evaluate("e => getComputedStyle(e).borderTopStyle") == "solid"
    for mode in ("light", "dark"):
        await page.emulate_media(color_scheme=mode)
        border, back = await field.evaluate(HEX_COLORS, ["borderTopColor", "backgroundColor"])
        assert contrast_ratio(border, back) >= 3


async def test_setup_wizard_creates_first_admin_and_signs_in(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    from karu_contrib.admin.setup import setup_url

    page, _console_errors, _page_errors = browser_page
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'setup.db'}",
            "SESSION_SECURE_COOKIE": "false",
        },
        root=STARTER_ROOT,
    )
    async with live_server(create_options(env)) as server:
        await server.app.migrator().run()
        await page.set_viewport_size({"width": 390, "height": 844})
        await page.goto(f"{server.url}/admin")
        await page.wait_for_url(f"{server.url}/admin/setup")
        assert await page.evaluate("document.documentElement.scrollWidth") == 390
        assert "karu admin:setup" in await page.inner_text("main")

        async with server.app.scope():
            signed = setup_url(server.app)
        query = signed.split("?", 1)[1]
        await page.goto(f"{server.url}/admin/setup?{query}")
        await page.wait_for_url(f"{server.url}/admin/setup")
        assert page.url == f"{server.url}/admin/setup"
        await page.fill("#field-name", "Ada Lovelace")
        await page.fill("#email", "ada@example.com")
        await page.fill("#password", PASSWORD)
        await page.fill("#password-confirmation", PASSWORD)
        await page.click("button[type=submit]")
        await page.wait_for_url(f"{server.url}/admin")
        assert "Setup is complete" in await page.inner_text("main")

        response = await page.goto(f"{server.url}/admin/setup")
        assert response is not None and response.status == 404


async def test_links_on_a_phone_are_easy_to_hit(panel: tuple[str, Any]) -> None:
    url, page = panel
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(f"{url}/data/notes")
    await page.locator("tbody a").first.click()
    crumb = page.locator(".crumb a")
    await crumb.wait_for()
    assert (await crumb.bounding_box())["height"] >= 44


async def test_the_header_of_the_teams_pages_clears_the_status_bar(
    browser_page: tuple[Any, list[str], list[str]],
) -> None:
    page, _console_errors, _page_errors = browser_page
    package = Path(karu_contrib.teams.__file__).parent
    sheets = (package.parent / "_frame/assets/frame.css", package / "assets/teams.css")
    css = "".join(sheet.read_text(encoding="utf-8") for sheet in sheets)
    await page.set_content(
        f"<style>{css}</style><body class='teams-body'>"
        "<header class='top teams-top'><a class='brand teams-brand' href='/'>ab</a></header>"
    )
    await under_a_notch(page, top=47)
    brand = await page.locator(".teams-brand").bounding_box()
    assert brand["y"] >= 47
    assert brand["width"] >= 44


async def test_the_panel_is_part_of_the_installed_app_under_its_strict_policy(
    panel: tuple[str, Any],
) -> None:
    url, page = panel
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    await page.goto(f"{url}/data/notes")
    await page.wait_for_function("navigator.serviceWorker.controller !== null")
    devtools = await page.context.new_cdp_session(page)
    found = await devtools.send("Page.getAppManifest")
    assert found["url"].endswith("/manifest.webmanifest?lang=en")
    assert found["errors"] == []
    assert errors == []
    stored = await page.evaluate(
        "async () => (await Promise.all((await caches.keys()).map(async name =>"
        " (await (await caches.open(name)).keys()).map(request => request.url)))).flat()"
    )
    assert not [address for address in stored if "/admin/data" in address]
