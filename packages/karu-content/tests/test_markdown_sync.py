"""Tests for syncing ``.md`` files with YAML/TOML frontmatter and CLI commands."""

from __future__ import annotations

from pathlib import Path

from content_app import Browser, app_options


async def test_sync_markdown_yaml_and_toml_with_idempotency_and_prune(tmp_path: Path) -> None:
    articles_dir = tmp_path / "articles"
    assets_dir = tmp_path / "assets"
    articles_dir.mkdir()
    assets_dir.mkdir()

    article_file = articles_dir / "hello-world.md"
    article_file.write_text(
        """---
title: Hello From Markdown
slug: hello-from-md
summary: Synced from disk
status: published
author: Anto Subash
tags: [markdown, karu]
---

## Section One

Synced cleanly into the database.
""",
        encoding="utf-8",
    )

    asset_file = assets_dir / "starter-kit.md"
    asset_file.write_text(
        """+++
title = "Starter Kit"
status = "published"
tags = ["kit", "assets"]

[fields]
download_url = "https://example.com/kit.zip"
file_size = "1.2 MB"
license = "mit"
+++

Download the starter kit.
""",
        encoding="utf-8",
    )

    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        # First sync creates both entries
        res = await client.command().run("content:sync")
        assert res.exit_code == 0
        assert "created=2" in res.output

        # Both are publicly served with tags and custom fields
        (await client.get("/articles/hello-from-md")).assert_ok().assert_see("Hello From Markdown")
        (await client.get("/articles?tag=markdown")).assert_ok().assert_see("Hello From Markdown")
        (await client.get("/assets/starter-kit")).assert_ok().assert_see("1.2 MB")

        # Second sync skips unchanged files
        res2 = await client.command().run("content:sync")
        assert res2.exit_code == 0
        assert "skipped=2" in res2.output

        # Updating a file updates the DB entry
        article_file.write_text(
            article_file.read_text(encoding="utf-8").replace(
                "Hello From Markdown", "Updated From Markdown"
            ),
            encoding="utf-8",
        )
        res3 = await client.command().run("content:sync")
        assert res3.exit_code == 0
        assert "updated=1" in res3.output
        assert "skipped=1" in res3.output
        (await client.get("/articles/hello-from-md")).assert_ok().assert_see(
            "Updated From Markdown"
        )

        # Removing a file and syncing with --prune deletes its DB entry
        asset_file.unlink()
        res4 = await client.command().run("content:sync", "--prune")
        assert res4.exit_code == 0
        assert "pruned=1" in res4.output
        (await client.get("/assets/starter-kit")).assert_not_found()

        # content:entries lists remaining synced entry
        list_res = await client.command().run("content:entries")
        assert list_res.exit_code == 0
        assert "hello-from-md" in list_res.output


async def test_cli_publish_draft_entry(tmp_path: Path) -> None:
    news_dir = tmp_path / "news"
    news_dir.mkdir()
    (news_dir / "upcoming.md").write_text(
        """---
title: Upcoming News
status: draft
---

Coming soon.
""",
        encoding="utf-8",
    )

    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        assert (await client.command().run("content:sync")).exit_code == 0
        (await client.get("/news/upcoming")).assert_not_found()

        pub = await client.command().run("content:publish", "news", "upcoming")
        assert pub.exit_code == 0
        (await client.get("/news/upcoming")).assert_ok().assert_see("Upcoming News")


async def test_sync_markdown_slug_collision_records_error_without_aborting_batch(
    tmp_path: Path,
) -> None:
    articles_dir = tmp_path / "articles"
    news_dir = tmp_path / "news"
    articles_dir.mkdir()
    news_dir.mkdir()

    (articles_dir / "a-first.md").write_text(
        "---\ntitle: First\nslug: shared-slug\nstatus: published\n---\n\nFirst body.",
        encoding="utf-8",
    )
    (articles_dir / "b-second.md").write_text(
        "---\ntitle: Second\nslug: second-slug\nstatus: published\n---\n\nSecond body.",
        encoding="utf-8",
    )
    # EOF closing delimiter with no trailing newline
    (news_dir / "eof-only.md").write_text(
        "---\ntitle: EOF Only\nslug: eof-only\nstatus: published\n---",
        encoding="utf-8",
    )

    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        res = await client.command().run("content:sync")
        assert res.exit_code == 0
        assert "created=3" in res.output

        # Edit b-second.md so its slug collides with a-first.md, and add a new valid file
        (articles_dir / "b-second.md").write_text(
            "---\ntitle: Second Colliding\nslug: shared-slug\nstatus: published\n---\n\nOops.",
            encoding="utf-8",
        )
        (news_dir / "c-valid.md").write_text(
            "---\ntitle: Still Synced\nslug: still-synced\nstatus: published\n---\n\nGood.",
            encoding="utf-8",
        )

        res2 = await client.command().run("content:sync")
        assert res2.exit_code == 1
        assert "collides" in res2.output
        # The valid file in the same batch was still created
        (await client.get("/news/still-synced")).assert_ok().assert_see("Still Synced")


async def test_cli_publish_supports_locale_option(tmp_path: Path) -> None:
    news_dir = tmp_path / "news"
    news_dir.mkdir()
    (news_dir / "launch-fr.md").write_text(
        "---\ntitle: Lancement\nslug: launch\nlocale: fr\nstatus: draft\n---\n\nBonjour.",
        encoding="utf-8",
    )

    async with Browser(app_options(content_dir=tmp_path)) as client, client.refresh_database():
        assert (await client.command().run("content:sync")).exit_code == 0
        pub = await client.command().run("content:publish", "news", "launch", "--locale", "fr")
        assert pub.exit_code == 0
        page = (await client.get("/news/launch?locale=fr")).assert_ok().assert_see("Lancement")
        assert '<html lang="en"' in page.text  # the visitor's language, and the entry has its own
        assert '<h1 lang="fr" dir="ltr">Lancement</h1>' in page.text
