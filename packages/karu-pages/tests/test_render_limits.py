"""What a page may render stays in proportion to what is stored."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Any

import pytest
from karu import App, db
from pages_app import Browser, app_options

from karu_pages import PagesPackage, anyone
from karu_pages.limits import MAX_RENDERED_BLOCKS, MAX_RENDERED_CHARS, render_budget
from karu_pages.models import Page, SyncedBlock
from karu_pages.richtext import render_richtext


def test_rich_text_drops_nul_characters() -> None:
    html = render_richtext("`\x00CODE1\x00`")

    assert html == render_richtext("`CODE1`")


def test_rich_text_keeps_code_inside_a_link() -> None:
    html = render_richtext("[see `x`](/docs) and `y`")

    assert '<a href="/docs">see <code>x</code></a> and <code>y</code>' in html


def test_long_rich_text_renders_in_a_moment() -> None:
    started = time.perf_counter()
    for part in ("[a](", "`a`"):
        render_richtext(part * 40_000)
    assert time.perf_counter() - started < 5


def _shows(slug: str) -> dict[str, Any]:
    return {"id": f"b-{slug}", "type": "synced-block", "props": {"synced_slug": slug}}


def _nested_sections(width: int, levels: int, last: dict[str, Any]) -> list[SyncedBlock]:
    """Return sections of which each shows the next one ``width`` times."""
    sections = [SyncedBlock(name="s0", slug="s0", blocks=[last])]
    for level in range(1, levels + 1):
        blocks = [_shows(f"s{level - 1}")] * width
        sections.append(SyncedBlock(name=f"s{level}", slug=f"s{level}", blocks=blocks))
    return sections


async def _publish(client: Browser, blocks: list[dict[str, Any]], *more: object) -> None:
    async with client.app.scope(), db.session() as session:
        session.add_all([Page(title="P", slug="p", status="published", blocks=blocks), *more])


async def test_a_page_stops_at_the_limit_of_blocks() -> None:
    heading = {"id": "h", "type": "heading", "props": {"text": "Hi"}}
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        await _publish(client, [_shows("s4")], *_nested_sections(40, 4, heading))

        async with asyncio.timeout(60):
            page = (await client.get("/pages/p")).assert_ok()

    assert 0 < page.text.count("kp-heading") <= MAX_RENDERED_BLOCKS


async def test_a_page_stops_growing_at_the_size_limit() -> None:
    footer = {
        "id": "f",
        "type": "footer",
        "props": {"brand_mode": "custom", "brand_name": "B" * 10_000, "copyright": "{brand}" * 100},
    }
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        await _publish(client, [_shows("s0")] * 40, *_nested_sections(1, 0, footer))
        page = (await client.get("/pages/p")).assert_ok()

    assert 1_000_000 < len(page.text) < MAX_RENDERED_CHARS + 1_100_000


async def test_a_form_is_found_in_nested_sections() -> None:
    form = {"id": "contact", "type": "form", "props": {}}
    sections = _nested_sections(40, 4, form)
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        await _publish(client, [_shows("s4")], *sections)
        async with asyncio.timeout(60):
            filled = {"name": "Ada", "email": "ada@example.com", "message": "Hi"}
            (await client.post("/pages/_forms/contact/p", data=filled)).assert_status(303)
            (await client.post("/pages/_forms/other/p", data={})).assert_status(404)


async def test_sections_nest_up_to_a_limit() -> None:
    heading = {"id": "h", "type": "heading", "props": {"text": "Hi"}}
    app = app_options(PagesPackage(can_edit=anyone))
    async with Browser(app) as client, client.refresh_database():
        sections = _nested_sections(1, 300, heading)
        await _publish(client, [_shows("s300"), _shows("s10")], *sections)
        page = (await client.get("/pages/p")).assert_ok()
        (await client.post("/pages/_forms/contact/p", data={})).assert_status(404)

    assert page.text.count("kp-heading") == 1


async def test_a_standard_library_logger_takes_the_warning_about_too_much(
    caplog: pytest.LogCaptureFixture,
) -> None:
    options = app_options(PagesPackage(can_edit=anyone))
    options = replace(options, logger=logging.getLogger("pages-limits"))
    async with App(options).scope():
        with render_budget() as budget:
            budget.blocks = 0
            assert not budget.start_block()

    assert "pages.too_much_to_render" in caplog.text
