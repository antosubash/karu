"""The package's migrations, oldest first. Add new ones at the end."""

from __future__ import annotations

from karu.migrate import Migration
from karu.schema import Blueprint, Schema


def _define_content_entries(t: Blueprint) -> None:
    t.id()
    t.string("collection_slug", 80).index()
    t.string("title", 255)
    t.string("slug", 180)
    t.string("locale", 16).default("en").index()
    t.text("summary").default("")
    t.string("body_format", 16).default("markdown").index()
    t.text("body_markdown").default("")
    t.json("blocks")
    t.json("fields")
    t.string("cover_image", 500).default("")
    t.string("status", 32).default("draft").index()
    t.timestamp_tz("published_at").nullable().index()
    t.timestamp_tz("publish_at").nullable().index()
    t.string("source_path", 500).nullable().index()
    t.string("source_hash", 64).nullable()
    t.string("author_id", 128).nullable().index()
    t.string("author_name", 160).default("")
    t.integer("reading_minutes").default(1)
    t.timestamps_tz()
    t.unique("collection_slug", "locale", "slug", name="uq_content_entries_col_locale_slug")
    t.index("collection_slug", "status", "published_at", name="ix_content_entries_col_status_pub")


def _define_content_tags(t: Blueprint) -> None:
    t.id()
    t.string("name", 80)
    t.string("slug", 100).unique()
    t.string("description", 300).default("")
    t.timestamps_tz()


def _define_content_entry_tags(t: Blueprint) -> None:
    t.id()
    t.big_integer("entry_id").index()
    t.big_integer("tag_id").index()
    t.foreign("entry_id", "content_entries", "id", on_delete="CASCADE")
    t.foreign("tag_id", "content_tags", "id", on_delete="CASCADE")
    t.unique("entry_id", "tag_id", name="uq_content_entry_tags_pair")


def _define_content_subscribers(t: Blueprint) -> None:
    t.id()
    t.string("email", 255).unique()
    t.string("name", 160).default("")
    t.string("status", 32).default("pending").index()
    t.string("token_hash", 64).default("").index()
    t.timestamp_tz("confirmed_at").nullable()
    t.timestamp_tz("unsubscribed_at").nullable()
    t.timestamps_tz()


def _define_content_newsletter_issues(t: Blueprint) -> None:
    t.id()
    t.big_integer("entry_id").nullable().index()
    t.string("subject", 255)
    t.string("preview_text", 300).default("")
    t.text("body_markdown").default("")
    t.string("status", 32).default("draft").index()
    t.timestamp_tz("sent_at").nullable().index()
    t.integer("recipient_count").default(0)
    t.integer("sent_count").default(0)
    t.integer("failed_count").default(0)
    t.string("author_id", 128).nullable().index()
    t.timestamps_tz()
    t.foreign("entry_id", "content_entries", "id", on_delete="SET NULL")


def _define_content_newsletter_deliveries(t: Blueprint) -> None:
    t.id()
    t.big_integer("issue_id").index()
    t.big_integer("subscriber_id").index()
    t.string("email", 255)
    t.string("status", 32).default("queued").index()
    t.timestamp_tz("sent_at").nullable()
    t.string("error", 500).default("")
    t.timestamps_tz()
    t.foreign("issue_id", "content_newsletter_issues", "id", on_delete="CASCADE")
    t.foreign("subscriber_id", "content_subscribers", "id", on_delete="CASCADE")
    t.unique("issue_id", "subscriber_id", name="uq_content_deliveries_issue_sub")


def _define_content_entry_snapshots(t: Blueprint) -> None:
    t.id()
    t.big_integer("entry_id").nullable().index()
    t.string("batch_id", 64).nullable().index()
    t.string("reason", 32).default("manual").index()
    t.string("note", 255).default("")
    t.string("collection_slug", 80).index()
    t.string("title", 255)
    t.string("slug", 180).index()
    t.string("locale", 16).default("en").index()
    t.text("summary").default("")
    t.string("body_format", 16).default("markdown")
    t.text("body_markdown").default("")
    t.json("blocks")
    t.json("fields")
    t.json("tags")
    t.string("cover_image", 500).default("")
    t.string("status", 32).default("draft")
    t.timestamp_tz("published_at").nullable()
    t.timestamp_tz("publish_at").nullable()
    t.string("author_id", 128).nullable().index()
    t.string("author_name", 160).default("")
    t.integer("reading_minutes").default(1)
    t.timestamps_tz()
    t.index("entry_id", "created_at", name="ix_content_snapshots_entry_created")


async def _create_content(schema: Schema) -> None:
    await schema.create("content_entries", _define_content_entries)
    await schema.create("content_tags", _define_content_tags)
    await schema.create("content_entry_tags", _define_content_entry_tags)
    await schema.create("content_subscribers", _define_content_subscribers)
    await schema.create("content_newsletter_issues", _define_content_newsletter_issues)
    await schema.create("content_newsletter_deliveries", _define_content_newsletter_deliveries)
    await schema.create("content_entry_snapshots", _define_content_entry_snapshots)


def _define_content_redirects(t: Blueprint) -> None:
    t.id()
    t.string("collection_slug", 80)
    t.string("locale", 16)
    t.string("slug", 180)
    t.big_integer("entry_id").index()
    t.timestamps_tz()
    t.foreign("entry_id", "content_entries", "id", on_delete="CASCADE")
    t.unique("collection_slug", "locale", "slug", name="uq_content_redirects_address")


async def _create_redirects(schema: Schema) -> None:
    await schema.create("content_redirects", _define_content_redirects)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(name="content_0001_create_content", up=_create_content),
    Migration(name="content_0002_create_redirects", up=_create_redirects),
)
