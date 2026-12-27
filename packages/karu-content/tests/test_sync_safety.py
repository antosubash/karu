"""What ``content:sync`` reads, and which entries it keeps when it can't read something."""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from content_app import (
    Browser,
    app_options,
    create_user,
    sign_in,
)
from karu import db

from karu_content import (
    ContentEntry,
    run_scheduled_publications,
    sync_markdown_dir,
)


async def test_an_entry_taken_offline_is_not_published_by_an_old_schedule(tmp_path: Path) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("synced.md").write_text(
        "---\nstatus: published\npublish_at: 2025-01-01T00:00:00Z\n---\nText"
    )
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        await create_user(client)
        token = await sign_in(client)
        async with client.app.scope():
            await sync_markdown_dir()
            async with db.session() as session:
                entry = (await session.scalars(sa.select(ContentEntry))).one()
        (await client.get("/articles/synced")).assert_ok()
        await client.post(f"/content-studio/entries/{entry.id}/unpublish", data={"_token": token})
        async with client.app.scope():
            assert (await run_scheduled_publications()).published == ()
        assert (await client.get("/articles/synced")).status_code == 404


async def test_sync_reads_only_files_inside_the_content_directory(tmp_path: Path) -> None:
    folder = tmp_path / "content" / "articles"
    folder.mkdir(parents=True)
    tmp_path.joinpath("outside.md").write_text("private")
    folder.joinpath("linked.md").symlink_to(tmp_path / "outside.md")
    folder.joinpath("shared.md").write_text("Text")
    folder.joinpath("also.md").symlink_to(folder / "shared.md")
    app = app_options(content_dir=tmp_path / "content")
    async with Browser(app) as client, client.refresh_database():
        report = await sync_markdown_dir()
        assert report.errors == (
            "articles/linked.md: links to a file outside the content directory",
        )
        async with db.session() as session:
            assert set(await session.scalars(sa.select(ContentEntry.slug))) == {"also", "shared"}


async def test_a_file_that_cannot_be_read_stops_no_other_and_loses_no_entry(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("first.md").write_text("Text")
    async with (
        Browser(app_options(content_dir=tmp_path)) as client,
        client.refresh_database(),
    ):
        await sync_markdown_dir()
        folder.joinpath("first.md").write_bytes(b"\xe9")
        folder.joinpath("second.md").write_text("Text")
        report = await sync_markdown_dir(prune=True)
        assert (report.created, report.pruned, len(report.errors)) == (1, 0, 1)


async def test_pruning_keeps_the_entries_of_a_directory_that_is_not_read(tmp_path: Path) -> None:
    folder, elsewhere = tmp_path / "content" / "articles", tmp_path / "elsewhere"
    folder.joinpath("sub").mkdir(parents=True)
    for name in ("first", "loop", "sub/second"):
        folder.joinpath(f"{name}.md").write_text("Text")
    app = app_options(content_dir=tmp_path / "content")
    async with Browser(app) as client, client.refresh_database():
        assert (await sync_markdown_dir()).created == 3
        folder.joinpath("loop.md").unlink()
        folder.joinpath("loop.md").symlink_to(folder / "loop.md")
        folder.joinpath("sub").rename(elsewhere)
        folder.joinpath("sub").symlink_to(elsewhere)
        report = await sync_markdown_dir(prune=True)
        assert (report.skipped, report.pruned, len(report.errors)) == (1, 0, 1)
        elsewhere.rename(tmp_path / "moved")  # now the link leads nowhere
        assert (await sync_markdown_dir(prune=True)).pruned == 0

        folder.parent.rename(tmp_path / "away")
        report = await sync_markdown_dir(prune=True)
        assert (report.pruned, len(report.errors)) == (0, 1)


@pytest.mark.parametrize(
    "frontmatter",
    [
        "---\ncover_image: http://[\npublish_at: 0001-01-01T00:00:00+14:00\n---\n",
        f"---\ntitle: a\x00b\ncover_image: https://example.com/{'a' * 600}\n---\n",
        f"---\nlist: {'[' * 9000}{']' * 9000}\n---\n",
        f"+++\nlist = {'[' * 9000}{']' * 9000}\n+++\n",
        '+++\ntitle = "a\\u0000b"\ntags = ["c\\u0000"]\n+++\n',
        f"+++\nnumber = {'9' * 5000}\n+++\n",
    ],
)
async def test_values_of_one_file_stop_no_other(tmp_path: Path, frontmatter: str) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("a.md").write_text(f"{frontmatter}[a](http://[)")
    folder.joinpath("b.md").write_text("---\nstatus: published\n---\nText")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        report = await sync_markdown_dir()
        assert report.created + len(report.errors) == 2
        (await client.get("/articles/b")).assert_ok()


async def test_a_custom_field_outside_fields_is_explained(tmp_path: Path) -> None:
    folder = tmp_path / "assets"
    folder.mkdir()
    folder.joinpath("tool.md").write_text("---\ndownload_url: https://example.com/a.zip\n---\nText")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        report = await sync_markdown_dir()

    assert report.errors == (
        "assets/tool.md: Download URL is required. Move download_url under `fields:`.",
    )


async def test_a_slash_in_a_slug_leaves_the_entry_with_an_address(tmp_path: Path) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("hello.md").write_text("---\nslug: 2026/hello\nstatus: published\n---\nText")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        await sync_markdown_dir()
        (await client.get("/articles/2026-hello")).assert_ok()
        # As 0.0.10 stored it, with the file unchanged since.
        async with db.session() as session:
            (await session.scalars(sa.select(ContentEntry))).one().slug = "2026/hello"
        assert (await sync_markdown_dir()).updated == 1
        (await client.get("/articles/2026-hello")).assert_ok()


async def test_a_path_too_long_to_store_is_listed(tmp_path: Path) -> None:
    folder = tmp_path / "articles"
    deep = folder.joinpath(*["d" * 200] * 3)
    deep.mkdir(parents=True)
    deep.joinpath("long.md").write_text("Text")
    folder.joinpath("short.md").write_text("Text")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        report = await sync_markdown_dir()
        assert report.created == 1
        (error,) = report.errors
        assert error.endswith("long.md: has a path of more than 500 characters")


async def test_a_new_file_takes_the_slug_that_another_gives_up(tmp_path: Path) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("zebra.md").write_text("---\nslug: news\n---\nOld")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        await sync_markdown_dir()
        folder.joinpath("zebra.md").write_text("---\nslug: archive\n---\nOld")
        folder.joinpath("apple.md").write_text("---\nslug: news\n---\nNew")
        report = await sync_markdown_dir()
        assert (report.created, report.updated, report.errors) == (1, 1, ())


async def test_a_changed_file_without_a_date_keeps_its_publication_date(tmp_path: Path) -> None:
    folder = tmp_path / "articles"
    folder.mkdir()
    folder.joinpath("post.md").write_text("---\nstatus: published\n---\nOne")
    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        await sync_markdown_dir()
        async with db.session() as session:
            first = (await session.scalars(sa.select(ContentEntry.published_at))).one()
        folder.joinpath("post.md").write_text("---\nstatus: published\n---\nTwo")
        assert (await sync_markdown_dir()).updated == 1
        async with db.session() as session:
            assert (await session.scalars(sa.select(ContentEntry.published_at))).one() == first
