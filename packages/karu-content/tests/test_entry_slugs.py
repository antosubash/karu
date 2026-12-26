"""Addresses of entries and tags in every script."""

from __future__ import annotations

import unicodedata
from pathlib import Path
from urllib.parse import quote

import pytest
import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_entry_via_studio,
    create_user,
    sign_in,
)
from karu import db

from karu_content import ContentEntry, ContentTag

TITLE = "أخبار الفريق"
SLUG = "أخبار-الفريق"


async def test_an_arabic_title_gets_an_arabic_address() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        await create_entry_via_studio(client, token, title=TITLE, tags="أخبار، Python")

        (await client.get(f"/articles/{quote(SLUG)}")).assert_ok().assert_see(TITLE)
        # However the address was typed.
        decomposed = unicodedata.normalize("NFD", SLUG)
        assert decomposed != SLUG
        (await client.get(f"/articles/{quote(decomposed)}")).assert_ok().assert_see(TITLE)
        (await client.get(f"/articles?tag={quote('أخبار')}")).assert_ok().assert_see(TITLE)
        (await client.get("/articles")).assert_ok().assert_see(f"/articles/{quote(SLUG)}")
        (await client.get("/articles/rss.xml")).assert_ok().assert_see(quote(SLUG))


async def test_a_tag_of_no_letters_is_said_and_not_dropped() -> None:
    async with Browser(app_options()) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        refused = await client.post(
            "/content-studio/entries",
            data={"_token": token, "collection_slug": "articles", "title": "A", "tags": "ok, !!"},
        )
        refused.assert_status(422).assert_see("A tag needs at least one letter or number: !!")


async def test_an_older_tag_and_synced_file_keep_their_address(tmp_path: Path) -> None:
    (tmp_path / "articles").mkdir()
    file = tmp_path / "articles" / "Über 東京.md"
    file.write_text("---\ntitle: T\ntags: ['東京 Guide']\n---\nOne.\n", encoding="utf-8")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        # What 0.0.8 stored of both names: their Latin part.
        async with client.app.scope(), db.session() as session:
            session.add(ContentTag(name="東京 Guide", slug="guide"))
            session.add(
                ContentEntry(
                    collection_slug="articles",
                    title="T",
                    slug="uber",
                    source_path="articles/Über 東京.md",
                )
            )
        assert (await client.command().run("content:sync")).exit_code == 0

        async with client.app.scope(), db.session() as session:
            entries = (await session.scalars(sa.select(ContentEntry.slug))).all()
            tags = (await session.scalars(sa.select(ContentTag.slug))).all()
        assert list(entries) == ["uber"]
        assert list(tags) == ["guide"]


@pytest.mark.parametrize(
    ("written", "stored"),
    [("guides/東京-setup", "guides/setup"), ("guides / 東京-setup", "guides-setup")],
)
async def test_an_older_slug_of_a_synced_file_stays(
    tmp_path: Path, written: str, stored: str
) -> None:
    (tmp_path / "articles").mkdir()
    file = tmp_path / "articles" / "setup.md"
    file.write_text(f"---\ntitle: T\nslug: {written}\n---\nOne.\n", encoding="utf-8")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        async with client.app.scope(), db.session() as session:
            session.add(
                ContentEntry(
                    collection_slug="articles",
                    title="T",
                    slug=stored,
                    source_path="articles/setup.md",
                )
            )
        assert (await client.command().run("content:sync")).exit_code == 0
        async with client.app.scope(), db.session() as session:
            assert list(await session.scalars(sa.select(ContentEntry.slug))) == [stored]
