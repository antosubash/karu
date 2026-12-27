"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define_pages(t: Blueprint) -> None:
    t.id()
    t.string("title", 255)
    t.string("slug", 160).unique()
    t.text("description").default("")
    t.string("status", 32).default("draft").index()
    t.json("blocks")
    t.timestamp_tz("published_at").nullable()
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.index("updated_at")


async def _create_pages(schema: Schema) -> None:
    await schema.create("pages", _define_pages)


def _define_pages_snapshots(t: Blueprint) -> None:
    t.id()
    t.big_integer("page_id").nullable().index()
    t.string("batch_id", 64).nullable().index()
    t.string("reason", 32).default("manual").index()
    t.string("note", 255).default("")
    t.string("title", 255)
    t.string("slug", 160).index()
    t.text("description").default("")
    t.string("status", 32).default("draft")
    t.json("blocks")
    t.timestamp_tz("published_at").nullable()
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.index("created_at")


async def _create_pages_snapshots(schema: Schema) -> None:
    await schema.create("pages_snapshots", _define_pages_snapshots)


def _alter_pages_cms(t: Blueprint) -> None:
    t.string("locale", 16).default("en").index()
    t.string("og_image", 500).default("")
    t.string("canonical_url", 500).default("")
    t.boolean("noindex").default(False)
    t.boolean("is_homepage").default(False).index()
    t.string("published_title", 255).nullable()
    t.text("published_description").nullable()
    t.string("published_og_image", 500).nullable()
    t.json("published_blocks").nullable()
    t.timestamp_tz("publish_at").nullable().index()
    t.timestamp_tz("unpublish_at").nullable().index()
    t.integer("version").default(1)
    t.drop_unique("uq_pages_slug")
    t.unique("locale", "slug", name="uq_pages_locale_slug")


def _alter_pages_snapshots_cms(t: Blueprint) -> None:
    t.string("locale", 16).default("en").index()
    t.string("og_image", 500).default("")
    t.boolean("noindex").default(False)


def _define_pages_redirects(t: Blueprint) -> None:
    t.id()
    t.string("locale", 16).default("en").index()
    t.string("from_slug", 160)
    t.string("to_slug", 160)
    t.integer("status_code").default(301)
    t.timestamps_tz()
    t.unique("locale", "from_slug", name="uq_pages_redirects_locale_from")


def _define_pages_synced_blocks(t: Blueprint) -> None:
    t.id()
    t.string("name", 160)
    t.string("slug", 160).unique()
    t.string("description", 500).default("")
    t.json("blocks")
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()


def _define_pages_media(t: Blueprint) -> None:
    t.id()
    t.string("filename", 255)
    t.string("storage_path", 500).unique()
    t.string("content_type", 128)
    t.big_integer("size_bytes").default(0)
    t.string("alt", 255).default("")
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.index("created_at")


def _define_pages_form_submissions(t: Blueprint) -> None:
    t.id()
    t.big_integer("page_id").nullable().index()
    t.string("page_slug", 160).index()
    t.string("form_id", 64).index()
    t.json("data")
    t.timestamps_tz()
    t.index("created_at")


async def _add_cms_features(schema: Schema) -> None:
    await schema.alter("pages", _alter_pages_cms)
    await schema.alter("pages_snapshots", _alter_pages_snapshots_cms)
    await schema.create("pages_redirects", _define_pages_redirects)
    await schema.create("pages_synced_blocks", _define_pages_synced_blocks)
    await schema.create("pages_media", _define_pages_media)
    await schema.create("pages_form_submissions", _define_pages_form_submissions)


def _alter_pages_chrome_refs(t: Blueprint) -> None:
    t.string("header_slug", 160).nullable()
    t.string("footer_slug", 160).nullable()


def _define_pages_menus(t: Blueprint) -> None:
    t.id()
    t.string("name", 160)
    t.string("slug", 160)
    t.string("locale", 16).default("en").index()
    t.string("description", 500).default("")
    t.json("items")
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.unique("locale", "slug", name="uq_pages_menus_locale_slug")


def _define_pages_chrome(t: Blueprint) -> None:
    t.id()
    t.string("kind", 16).index()
    t.string("name", 160)
    t.string("slug", 160)
    t.string("locale", 16).default("en").index()
    t.string("description", 500).default("")
    t.boolean("is_default").default(False).index()
    t.json("blocks")
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.unique("locale", "kind", "slug", name="uq_pages_chrome_locale_kind_slug")


async def _add_menus_and_chrome(schema: Schema) -> None:
    await schema.alter("pages", _alter_pages_chrome_refs)
    await schema.alter("pages_snapshots", _alter_pages_chrome_refs)
    await schema.create("pages_menus", _define_pages_menus)
    await schema.create("pages_chrome", _define_pages_chrome)


def _alter_pages_snapshots_published(t: Blueprint) -> None:
    t.string("published_title", 255).nullable()
    t.text("published_description").nullable()
    t.string("published_og_image", 500).nullable()
    t.json("published_blocks").nullable()


async def _add_snapshot_published_copy(schema: Schema) -> None:
    await schema.alter("pages_snapshots", _alter_pages_snapshots_published)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="pages_0001_create_pages", up=_create_pages),
    Migration(name="pages_0002_create_pages_snapshots", up=_create_pages_snapshots),
    Migration(name="pages_0003_cms_features", up=_add_cms_features),
    Migration(name="pages_0004_menus_and_chrome", up=_add_menus_and_chrome),
    Migration(name="pages_0005_snapshot_published_copy", up=_add_snapshot_published_copy),
)
