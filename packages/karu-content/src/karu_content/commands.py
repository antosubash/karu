"""CLI commands for syncing Markdown files, publishing entries, and sending newsletters."""

from __future__ import annotations

from pathlib import Path

import click
import sqlalchemy as sa
from karu import dates, db, services_of
from karu.console import ConsoleContext
from karu_pages import normalize_locale

from karu_content.caching import bump_content_cache_generation
from karu_content.events import EntryPublished, emit
from karu_content.models import ContentEntry, Subscriber
from karu_content.newsletter import dispatch_issue
from karu_content.scheduling import run_scheduled_publications
from karu_content.settings import Settings
from karu_content.sync_markdown import sync_markdown_dir


class SyncContentCommand:
    """Sync Markdown ``.md`` files with frontmatter from ``content_dir`` into the database."""

    name = "content:sync"
    description = "Sync Markdown files with frontmatter into content_entries."
    params = (
        click.Argument(["path"], required=False, default=""),
        click.Option(
            ["--prune"],
            is_flag=True,
            default=False,
            help="Delete synced entries whose .md file was removed.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        raw_path = str(c.params["path"] or "").strip()
        prune = bool(c.params["prune"])
        target = Path(raw_path) if raw_path else services_of(Settings).content_dir
        if target is None:
            raise click.ClickException(
                "No content_dir configured. Pass a directory path or set "
                "ContentPackage(content_dir=...)."
            )
        report = await sync_markdown_dir(target, prune=prune)
        c.info(
            f"Synced {target}: created={report.created}, updated={report.updated}, "
            f"skipped={report.skipped}, pruned={report.pruned}."
        )
        for err in report.errors:
            c.warning(err)
        return 1 if report.errors else 0


class ListEntriesCommand:
    """List entries across all configured collections."""

    name = "content:entries"
    description = "List content entries managed by karu-content."

    async def handle(self, c: ConsoleContext) -> int:
        async with db.session(read_only=True) as session:
            items = list(
                (
                    await session.scalars(
                        sa.select(ContentEntry).order_by(ContentEntry.updated_at.desc())
                    )
                ).all()
            )
        if not items:
            c.info("No content entries yet.")
            return 0
        rows = [
            (
                str(item.id),
                item.collection_slug,
                item.slug,
                item.title,
                item.body_format,
                item.status,
            )
            for item in items
        ]
        c.table(("ID", "Collection", "Slug", "Title", "Format", "Status"), rows)
        return 0


class PublishEntryCommand:
    """Publish a draft entry by collection slug and entry slug."""

    name = "content:publish"
    description = "Publish a content entry by collection and slug."
    params = (
        click.Argument(["collection"]),
        click.Argument(["slug"]),
        click.Option(
            ["--locale"],
            default="",
            help="Locale of the entry to publish (defaults to ContentPackage.default_locale).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        col_slug = str(c.params["collection"]).strip()
        entry_slug = str(c.params["slug"]).strip()
        default_locale = services_of(Settings).default_locale
        locale = normalize_locale(str(c.params["locale"] or ""), default=default_locale)
        async with db.session() as session:
            entry = (
                await session.scalars(
                    sa.select(ContentEntry).where(
                        ContentEntry.collection_slug == col_slug,
                        ContentEntry.locale == locale,
                        ContentEntry.slug == entry_slug,
                    )
                )
            ).first()
            if entry is None:
                raise click.ClickException(f"Entry {col_slug}/{entry_slug} ({locale}) not found.")
            entry.status = "published"
            entry.published_at = entry.published_at or dates.now()
            entry.publish_at = None
            entry_id, title = entry.id, entry.title
            await session.flush()
        await bump_content_cache_generation()
        await emit(EntryPublished(entry_id, col_slug, entry_slug, title))
        c.info(f"Published {col_slug}/{entry_slug} ({locale}).")
        return 0


class ScheduleRunContentCommand:
    """Promote all draft entries whose ``publish_at`` timestamp is due."""

    name = "content:schedule-run"
    description = "Publish all due scheduled content entries."

    async def handle(self, c: ConsoleContext) -> int:
        report = await run_scheduled_publications()
        if not report.published:
            c.info("No scheduled entries due.")
            return 0
        c.info(f"Published {len(report.published)} entry(s): {', '.join(report.published)}.")
        return 0


class ListSubscribersCommand:
    """List newsletter subscribers."""

    name = "content:subscribers"
    description = "List newsletter subscribers managed by karu-content."

    async def handle(self, c: ConsoleContext) -> int:
        async with db.session(read_only=True) as session:
            subs = list(
                (
                    await session.scalars(
                        sa.select(Subscriber).order_by(Subscriber.created_at.desc())
                    )
                ).all()
            )
        if not subs:
            c.info("No newsletter subscribers yet.")
            return 0
        rows = [(str(s.id), s.email, s.name, s.status) for s in subs]
        c.table(("ID", "Email", "Name", "Status"), rows)
        return 0


class SendIssueCommand:
    """Queue a draft newsletter issue for delivery by ID."""

    name = "content:send-issue"
    description = "Queue a draft newsletter issue for delivery to confirmed subscribers."
    params = (click.Argument(["issue_id"], type=int),)

    async def handle(self, c: ConsoleContext) -> int:
        issue_id = int(c.params["issue_id"])
        try:
            count = await dispatch_issue(issue_id)
        except (LookupError, ValueError) as exc:
            raise click.ClickException(str(exc)) from exc
        c.info(f"Queued newsletter issue {issue_id} for {count} confirmed subscriber(s).")
        return 0
