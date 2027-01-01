"""The look of pages made with ``karu-pages``, in a real browser."""

from __future__ import annotations

import socket
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from browser_helpers import COLORS_BEHIND_TEXT, under_a_notch
from karu_contrib.content import ContentPackage, anyone
from karu_contrib.pages import PagesPackage
from karu_contrib.pages.models import Page, PageMenu

from app.database.migrations import MIGRATIONS
from app.models import User
from karu import Options, db
from karu.auth import ModelUsers
from karu.brand import Brand, ColorPair, ThemeTokens, contrast_ratio
from karu.config.env import read_testing_env
from karu.crypt import generate_key
from karu.dates import now
from karu.testing import live_server

pytestmark = pytest.mark.e2e

_ADD_CSS = """css => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(css);
  document.adoptedStyleSheets.push(sheet);
}"""

RED = ThemeTokens(accent=ColorPair("#990000", "#ff9999"))


def _block(kind: str, slots: dict[str, Any] | None = None, **props: Any) -> dict[str, Any]:
    return {"id": f"a-{kind}", "type": kind, "props": props, "slots": slots or {}}


CARD = {"title": "Boxes", "body": "Ready at eight.", "link_label": "Order", "link_url": "/o"}
FIELDS = [{"name": "email", "label": "Email", "kind": "email", "required": True}]
CTA = _block("cta", heading="Order", body="By eight.", button_label="Go", button_url="/go")
QUOTE = _block("richtext", body="> Fresh [daily](/x) at `8:00`")
BLOCKS = [
    _block("hero", heading="Bread", primary_label="Menu", primary_url="/menu", theme="default"),
    _block(
        "section", {"children": [_block("cards", columns="2", items=[CARD]), CTA]}, theme="dark"
    ),
    _block("section", {"children": [QUOTE]}, theme="accent"),
    _block("form", heading="Write to us", submit_label="Send", fields=FIELDS),
]


@pytest.fixture
async def page_url(tmp_path: Path) -> AsyncGenerator[str]:
    """The address of a published page, in an app with a red accent."""
    env = read_testing_env(
        {"APP_KEY": generate_key(), "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'pages.db'}"}
    )
    options = Options(
        env=env,
        packages=(PagesPackage(),),
        users=ModelUsers(User),
        brand=Brand(name="Bakery", tokens=RED),
    )
    async with live_server(options) as server:
        await server.app.migrator().run()
        async with server.app.scope(), db.session() as session:
            page = Page(title="Bread", slug="bread", status="published", blocks=BLOCKS)
            page.published_title, page.published_blocks = page.title, BLOCKS
            page.published_at = now()
            session.add(page)
        yield f"{server.url}/pages/bread"


async def _style(page: Any, selector: str, name: str) -> str:
    return await page.locator(selector).first.evaluate(
        "(element, name) => getComputedStyle(element)[name]", name
    )


async def test_a_published_page_has_the_colors_of_the_brand(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, console_errors, _page_errors = browser_page
    await page.goto(page_url)
    assert await _style(page, ".kp-hero .kp-btn-primary", "backgroundColor") == "rgb(153, 0, 0)"
    await page.emulate_media(color_scheme="dark")
    assert await _style(page, ".kp-hero .kp-btn-primary", "backgroundColor") == "rgb(255, 153, 153)"
    assert not [error for error in console_errors if "favicon" not in error and "404" not in error]


async def test_a_dark_section_uses_the_dark_colors_for_what_is_in_it(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.emulate_media(color_scheme="light")
    await page.goto(page_url)
    tokens = ThemeTokens()
    assert await _style(page, ".kp-theme-dark .kp-card", "backgroundColor") == _dark(tokens.surface)
    assert await _style(page, ".kp-theme-dark .kp-card-title", "color") == _dark(tokens.ink)


async def test_a_form_on_a_phone_is_easy_to_use(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.set_viewport_size({"width": 390, "height": 844})
    await page.goto(page_url)
    assert await page.evaluate("document.documentElement.scrollWidth") == 390
    form = await page.locator(".kp-form-block").bounding_box()
    assert form["x"] >= 16
    assert form["x"] + form["width"] <= 390 - 16
    for control in ("input[type=email]", "button[type=submit]"):
        assert (await page.locator(f".kp-form-block {control}").bounding_box())["height"] >= 44
    assert await _style(page, "input[type=email]", "fontSize") == "16px"


async def test_the_css_of_the_app_wins_over_a_block(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.goto(page_url)
    # A plain element is the weakest selector there is, and Tailwind's reset is in its base layer.
    title = ".kp-hero-title"
    await page.evaluate(_ADD_CSS, "@layer base { h1 { font-size: 7px } }")  # as Tailwind's reset
    assert await _style(page, title, "fontSize") != "7px"
    await page.evaluate(_ADD_CSS, "h1 { font-size: 7px }")
    assert await _style(page, title, "fontSize") == "7px"


async def test_text_stays_readable_in_nested_themes(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.goto(page_url)
    for mode in ("light", "dark"):
        await page.emulate_media(color_scheme=mode)
        for part in (".kp-richtext blockquote", ".kp-richtext a", ".kp-richtext code"):
            text, back = await page.locator(part).evaluate(COLORS_BEHIND_TEXT)
            assert contrast_ratio(text, back) >= 4.5, (mode, part)
        for part in (".kp-cta-title", ".kp-cta-body", ".kp-btn-primary"):
            text, back = await page.locator(f".kp-cta {part}").first.evaluate(COLORS_BEHIND_TEXT)
            assert contrast_ratio(text, back) >= 4.5, (mode, part)


async def test_blocks_in_a_template_of_the_app_keep_their_buttons(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.goto(page_url)
    await page.evaluate("document.querySelector('.kp-page').classList.remove('kp-page')")
    assert await _style(page, ".kp-hero .kp-btn-primary", "backgroundColor") == "rgb(153, 0, 0)"


def _dark(pair: Any) -> str:
    digits = pair.dark.removeprefix("#")
    return f"rgb({', '.join(str(int(digits[at : at + 2], 16)) for at in (0, 2, 4))})"


async def test_a_message_is_sent_and_a_refused_one_keeps_what_was_typed(
    page_url: str, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    page, _console_errors, _page_errors = browser_page
    await page.goto(page_url)
    sent = page.locator(".kp-form-sent")
    assert not await sent.is_visible()

    # The browser's own check is skipped, to see the server's.
    await page.evaluate("document.querySelector('.kp-public-form').noValidate = true")
    await page.fill(".kp-form-block input[type=email]", "not an address")
    await page.click(".kp-form-block button[type=submit]")
    await page.wait_for_load_state()
    field = page.locator(".kp-form-block input[type=email]")
    assert await field.input_value() == "not an address"
    assert await field.evaluate("element => element === document.activeElement")

    await field.fill("ada@example.com")
    await page.click(".kp-form-block button[type=submit]")
    await page.wait_for_url("**#kp-sent-a-form")
    assert await sent.is_visible()


async def test_header_and_footer_menus_work_on_desktop_and_phone_with_accessible_contrast(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    from karu_contrib.pages import PageMenu, SiteChrome

    env = read_testing_env(
        {"APP_KEY": generate_key(), "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'chrome.db'}"}
    )
    options = Options(
        env=env,
        packages=(PagesPackage(),),
        users=ModelUsers(User),
        brand=Brand(name="Northstar", tagline="Built for speed.", tokens=RED),
    )
    async with live_server(options) as server:
        await server.app.migrator().run()
        async with server.app.scope(), db.session() as session:
            session.add_all(
                [
                    PageMenu(
                        name="Main",
                        slug="main",
                        items=[
                            {
                                "id": "m1",
                                "label": "About",
                                "kind": "page",
                                "page_slug": "about",
                                "url": "",
                                "target": "",
                                "children": [],
                            },
                            {
                                "id": "m2",
                                "label": "Resources",
                                "kind": "url",
                                "url": "",
                                "page_slug": "",
                                "target": "",
                                "children": [
                                    {
                                        "id": "m3",
                                        "label": "Guides",
                                        "kind": "url",
                                        "url": "/guides",
                                        "page_slug": "",
                                        "target": "",
                                        "children": [],
                                    }
                                ],
                            },
                        ],
                    ),
                    PageMenu(
                        name="Company",
                        slug="footer-company",
                        items=[
                            {
                                "id": "f1",
                                "label": "Privacy",
                                "kind": "url",
                                "url": "/privacy",
                                "page_slug": "",
                                "target": "",
                                "children": [],
                            }
                        ],
                    ),
                    SiteChrome(
                        kind="header",
                        name="Main Header",
                        slug="main-header",
                        is_default=True,
                        blocks=[
                            _block(
                                "navbar",
                                menu_slug="main",
                                brand_mode="app",
                                cta_label="Get started",
                                cta_url="/start",
                            )
                        ],
                    ),
                    SiteChrome(
                        kind="footer",
                        name="Main Footer",
                        slug="main-footer",
                        is_default=True,
                        blocks=[
                            _block(
                                "footer",
                                brand_mode="app",
                                columns=[{"menu_slug": "footer-company", "heading": ""}],
                                copyright="© {year} {brand}.",
                                theme="dark",
                            )
                        ],
                    ),
                    Page(
                        title="About",
                        slug="about",
                        status="published",
                        published_title="About",
                        published_blocks=[_block("heading", text="About Northstar")],
                        blocks=[_block("heading", text="About Northstar")],
                        published_at=now(),
                    ),
                ]
            )

        page, console_errors, _page_errors = browser_page
        await page.set_viewport_size({"width": 1280, "height": 800})
        await page.goto(f"{server.url}/pages/about")

        # Desktop shows header nav & active link + dark footer with readable contrast
        assert await page.locator(".kp-navbar-nav a[aria-current='page']").text_content() == "About"
        await page.locator(".kp-nav-trigger").click()
        assert await page.locator(".kp-nav-submenu a", has_text="Guides").is_visible()

        for mode in ("light", "dark"):
            await page.emulate_media(color_scheme=mode)
            for selector in (
                ".kp-navbar-brand-name",
                ".kp-navbar-nav .kp-nav-link",
                ".kp-footer .kp-footer-heading",
                ".kp-footer .kp-nav-link",
            ):
                text, back = await page.locator(selector).first.evaluate(COLORS_BEHIND_TEXT)
                assert contrast_ratio(text, back) >= 4.5, (mode, selector)

        # Phone switches cleanly to zero-JS mobile menu with no horizontal overflow
        await page.set_viewport_size({"width": 390, "height": 844})
        assert await page.evaluate("document.documentElement.scrollWidth") == 390
        assert await page.locator(".kp-nav-mobile-toggle").is_visible()
        await page.locator(".kp-nav-mobile-toggle").click()
        assert await page.locator(".kp-nav-mobile-panel a", has_text="Guides").is_visible()
        assert not [err for err in console_errors if "favicon" not in err and "404" not in err]


async def test_a_page_on_an_installed_phone_app(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    env = read_testing_env(
        {"APP_KEY": generate_key(), "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'phone.db'}"}
    )
    options = Options(env=env, packages=(PagesPackage(),), users=ModelUsers(User))
    blocks = [
        _block("navbar", menu_slug="main", cta_label="Order", cta_url="/o", sticky=True),
        _block("richtext", body="See https://example.com/" + "a" * 120 + " and `" + "b" * 90 + "`"),
    ]
    page, _console_errors, _page_errors = browser_page
    async with live_server(options) as server:
        await server.app.migrator().run()
        async with server.app.scope(), db.session() as session:
            row = Page(title="Phone", slug="phone", status="published", blocks=blocks)
            row.published_title, row.published_blocks = row.title, blocks
            row.published_at = now()
            session.add(row)
            links = [{"label": f"Link {number}", "url": "/o"} for number in range(8)]
            session.add(PageMenu(name="Main", slug="main", items=links))
        await page.set_viewport_size({"width": 844, "height": 390})
        await page.goto(f"{server.url}/pages/phone")
        await under_a_notch(page, left=47, right=47)
        assert (await page.locator(".kp-navbar-brand").bounding_box())["x"] >= 47
        assert await page.evaluate("document.documentElement.scrollWidth") == 844
        await page.set_viewport_size({"width": 320, "height": 640})
        assert await page.evaluate("document.documentElement.scrollWidth") == 320

        # The menu of a header that stays in place scrolls to its last link.
        await page.set_viewport_size({"width": 667, "height": 375})
        await under_a_notch(page, bottom=21)
        await page.locator(".kp-nav-mobile-toggle").click()
        last = page.locator(".kp-nav-mobile-panel").get_by_role("link", name="Order")
        await last.scroll_into_view_if_needed()
        box = await last.bounding_box()
        assert box["y"] + box["height"] <= 375 - 21


async def test_the_content_studio_fits_a_phone(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'studio.db'}",
            "SESSION_SECURE_COOKIE": "false",
        }
    )
    options = Options(
        env=env,
        packages=(PagesPackage(can_edit=anyone), ContentPackage(can_edit=anyone)),
        users=ModelUsers(User),
    )
    page, _console_errors, _page_errors = browser_page
    async with live_server(options) as server:
        await server.app.migrator().run()
        await page.set_viewport_size({"width": 320, "height": 640})
        await page.goto(f"{server.url}/content-studio/login")
        await page.get_by_role("link", name="Back to site").wait_for()
        assert await page.locator("#email").get_attribute("autocomplete") == "username"
        assert (await page.get_by_role("button", name="Sign in").bounding_box())["height"] >= 44
        assert await page.evaluate("document.documentElement.scrollWidth") == 320
        logo_height = await page.evaluate("""async () => {
            const load = (href) => new Promise((done) => {
                const link = document.createElement("link");
                Object.assign(link, {rel: "stylesheet", href});
                link.onload = done;
                document.head.append(link);
            });
            await load("/vendor/pages/pages.css");
            document.querySelector("main, body").insertAdjacentHTML("beforeend", `
                <h1>${"long".repeat(60)}</h1>
                <img class="kp-navbar-logo" id="logo" width="600" height="200" alt="">
            `);
            return getComputedStyle(document.getElementById("logo")).height;
        }""")
        assert await page.evaluate("document.documentElement.scrollWidth") == 320
        # The page builder's own size, not that of any picture.
        assert 29 < float(logo_height.removesuffix("px")) < 30


async def test_the_studio_warns_before_unsaved_changes_are_left(
    tmp_path: Path, browser_page: tuple[Any, list[str], list[str]]
) -> None:
    with socket.socket() as probe:  # the forms post to APP_URL, so it names the server's port
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = read_testing_env(
        {
            "APP_KEY": generate_key(),
            "APP_URL": f"http://127.0.0.1:{port}",
            "DB_URL": f"sqlite+aiosqlite:///{tmp_path / 'leave.db'}",
            "SESSION_SECURE_COOKIE": "false",
        }
    )
    options = Options(
        env=env,
        packages=(PagesPackage(can_edit=anyone), ContentPackage(can_edit=anyone)),
        users=ModelUsers(User),
        migrations=MIGRATIONS,
    )
    page, _console_errors, page_errors = browser_page
    async with live_server(options, port=port) as server:
        await server.app.migrator().run()
        hashed = await server.app.hasher.make("secret-pass-123")
        async with server.app.scope(), db.session() as session:
            session.add(User(name="Ada", email="ada@example.com", password=hashed))
        await page.goto(f"{server.url}/content-studio/login")
        await page.fill("#email", "ada@example.com")
        await page.fill("#password", "secret-pass-123")
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_url(f"{server.url}/content-studio")

        asked: list[str] = []

        async def stay(dialog: Any) -> None:
            asked.append(dialog.type)
            await dialog.dismiss()

        page.on("dialog", stay)
        # Nothing typed: leaving asks nothing.
        await page.goto(f"{server.url}/content-studio/entries/new")
        await page.get_by_role("link", name="All entries").click()
        await page.wait_for_url(f"{server.url}/content-studio")
        assert asked == []

        await page.goto(f"{server.url}/content-studio/entries/new")
        await page.fill("#title", "Bread")
        await page.get_by_role("link", name="All entries").click()
        await page.wait_for_timeout(300)
        assert asked == ["beforeunload"]
        assert page.url.endswith("/entries/new")

        # Enter saves, and saving asks nothing.
        await page.press("#title", "Enter")
        await page.wait_for_url("**/edit")
        await page.fill("#title", "Rye bread")
        await page.get_by_role("button", name="Publish", exact=True).click()
        await page.get_by_role("button", name="Unpublish").wait_for()
        assert await page.input_value("#title") == "Rye bread"
        assert asked == ["beforeunload"]

        # Signed out meanwhile: the form stays, and saves after a new sign-in.
        await page.fill("#title", "Sourdough")
        cookies = await page.context.cookies()
        await page.context.clear_cookies()
        await page.get_by_role("button", name="Save", exact=True).click()
        await page.locator("[data-kc-signed-out]").wait_for()
        assert await page.input_value("#title") == "Sourdough"
        await page.context.add_cookies(cookies)
        await page.get_by_role("button", name="Save", exact=True).click()
        await page.get_by_role("heading", name="Sourdough").wait_for()

        # A form left behind is offered again.
        page.remove_listener("dialog", stay)
        page.on("dialog", lambda dialog: dialog.accept())
        edit = page.url
        await page.fill("#title", "Baguette")
        await page.get_by_role("link", name="All entries").click()
        await page.wait_for_url(f"{server.url}/content-studio")
        await page.goto(edit)
        await page.get_by_role("button", name="Restore my changes").click()
        assert await page.input_value("#title") == "Baguette"
    assert not page_errors
