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
            f"skipped={report.skipped}, pruned={report.pruned}, errors={len(report.errors)}."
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


class ListSnapshotsCommand:
    """List stored content snapshots."""

    name = "content:snapshots"
    description = "List content snapshots (filterable by collection, slug, or batch)."
    params = (
        click.Option(["--collection"], default="", help="Filter by collection slug."),
        click.Option(["--slug"], default="", help="Filter by entry slug."),
        click.Option(["--batch"], default="", help="Filter by snapshot batch ID."),
        click.Option(["--limit"], type=int, default=50, help="Maximum snapshots to show."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu_content.snapshots import list_snapshots

        snaps = await list_snapshots(
            collection_slug=str(c.params["collection"] or "") or None,
            slug=str(c.params["slug"] or "") or None,
            batch_id=str(c.params["batch"] or "") or None,
            limit=int(c.params["limit"]),
        )
        if not snaps:
            c.info("No snapshots found.")
            return 0
        rows = [
            (
                str(s.id),
                f"{s.collection_slug}/{s.slug}",
                s.locale,
                s.reason,
                s.batch_id or "-",
                s.status,
            )
            for s in snaps
        ]
        c.table(("ID", "Entry", "Locale", "Reason", "Batch", "Status"), rows)
        return 0


class CreateSnapshotCommand:
    """Take a manual snapshot of one entry or all entries."""

    name = "content:snapshot"
    description = "Create a manual snapshot for one entry (collection/slug) or all entries."
    params = (
        click.Argument(["target"], required=False, default=""),
        click.Option(["--collection"], default="", help="Snapshot all entries in one collection."),
        click.Option(["--locale"], default="", help="Locale when targeting a single entry."),
        click.Option(["--note"], default="", help="Optional snapshot note."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        from karu_content.snapshots import create_snapshot, snapshot_all_entries

        target = str(c.params["target"] or "").strip()
        note = str(c.params["note"] or "").strip()
        col_opt = str(c.params["collection"] or "").strip()
        if target:
            if "/" not in target:
                raise click.ClickException("Target must be in 'collection/slug' format.")
            col_slug, entry_slug = target.split("/", 1)
            default_locale = services_of(Settings).default_locale
            locale = normalize_locale(str(c.params["locale"] or ""), default=default_locale)
            async with db.session(read_only=True) as session:
                entry = (
                    await session.scalars(
                        sa.select(ContentEntry).where(
                            ContentEntry.collection_slug == col_slug.strip(),
                            ContentEntry.locale == locale,
                            ContentEntry.slug == entry_slug.strip(),
                        )
                    )
                ).first()
            if entry is None:
                raise click.ClickException(f"Entry {target} ({locale}) not found.")
            snap = await create_snapshot(entry.id, note=note, reason="manual")
            c.info(f"Saved snapshot #{snap.id} for {entry.collection_slug}/{entry.slug}.")
            return 0

        batch_id, snaps = await snapshot_all_entries(
            collection_slug=col_opt or None,
            note=note or "CLI manual snapshot",
            reason="manual",
        )
        if batch_id is None:
            c.info("No entries to snapshot.")
            return 0
        c.info(f"Saved {len(snaps)} snapshot(s) under batch {batch_id}.")
        return 0


class RollbackSnapshotCommand:
    """Restore a single snapshot ID or an entire snapshot batch ID."""

    name = "content:rollback"
    description = "Restore a content snapshot by ID or roll back a snapshot batch ID."
    params = (click.Argument(["target"]),)

    async def handle(self, c: ConsoleContext) -> int:
        from karu.db import NotFoundError

        from karu_content.snapshots import (
            SnapshotRestoreError,
            restore_batch,
            restore_snapshot,
        )

        target = str(c.params["target"] or "").strip()
        try:
            if target.isascii() and target.isdigit():
                entry, _safety = await restore_snapshot(int(target))
                c.info(f"Restored {entry.collection_slug}/{entry.slug} from snapshot #{target}.")
            else:
                report = await restore_batch(target)
                c.info(f"Rolled back {len(report.restored)} entry(s) from batch {report.batch_id}.")
            c.info("Entries that were live still are. To take one offline, unpublish it.")
        except (NotFoundError, SnapshotRestoreError) as exc:
            raise click.ClickException(str(exc)) from exc
        return 0
