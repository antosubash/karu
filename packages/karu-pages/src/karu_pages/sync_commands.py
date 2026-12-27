"""CLI commands for dev-to-prod export/import sync and snapshot rollback."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
import sqlalchemy as sa
from karu import db, services_of
from karu.console import ConsoleContext
from karu.db import NotFoundError

from karu_pages.blocks import is_valid_locale, normalize_locale, normalize_slug
from karu_pages.bundle import import_limit_warnings
from karu_pages.caching import warn_if_the_cache_is_not_shared
from karu_pages.models import Page
from karu_pages.restoring import (
    SnapshotRestoreError,
    restore_batch,
    restore_snapshot,
)
from karu_pages.settings import Settings
from karu_pages.snapshots import (
    create_snapshot,
    list_snapshots,
    snapshot_all_pages,
)
from karu_pages.sync import (
    IMPORT_MODES,
    MAX_IMPORT_BYTES,
    BundleError,
    dumps_bundle,
    export_bundle,
    import_bundle,
)


def _write_text_file(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _read_bytes_file(source: Path) -> bytes | None:
    if not source.is_file():
        return None
    with source.open("rb") as handle:
        return handle.read(MAX_IMPORT_BYTES + 1)


class ExportPagesCommand:
    """Export pages to a portable JSON bundle file (or stdout with '-')."""

    name = "pages:export"
    description = "Export pages to a portable JSON bundle for syncing across environments."
    params = (
        click.Argument(["output"], required=False, default="-"),
        click.Option(
            ["--slug"],
            multiple=True,
            help="Export only specific page slug(s). Repeatable.",
        ),
        click.Option(
            ["--published-only"],
            is_flag=True,
            default=False,
            help="Export only published pages.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        output = str(c.params["output"]).strip()
        slugs = tuple(str(item) for item in c.params["slug"]) if c.params["slug"] else None
        published_only = bool(c.params["published_only"])

        bundle = await export_bundle(slugs=slugs, published_only=published_only)
        rendered = dumps_bundle(bundle)
        contents = (
            f"{len(bundle['pages'])} page(s), {len(bundle['synced_blocks'])} synced section(s), "
            f"{len(bundle['media'])} image(s)"
        )
        warnings = [
            f"Left out, because its file is gone: {url}" for url in bundle.get("missing_media", ())
        ]
        warnings += import_limit_warnings(bundle, size=len(rendered.encode("utf-8")))
        for warning in warnings:
            # Stdout may be the bundle itself.
            if output == "-":
                click.echo(f"WARN {warning}", err=True)
            else:
                c.warning(warning)

        if output == "-":
            c.echo_raw(rendered.rstrip("\n"))
            return 0

        target = Path(output)
        await asyncio.to_thread(_write_text_file, target, rendered)
        c.info(f"Exported {contents} to {target}.")
        return 0


class ImportPagesCommand:
    """Import pages from a JSON bundle with dry-run diff and automatic pre-import snapshots."""

    name = "pages:import"
    description = "Import pages from a JSON bundle (auto-snapshots existing pages first)."
    params = (
        click.Argument(["source"]),
        click.Option(
            ["--mode"],
            type=click.Choice(IMPORT_MODES, case_sensitive=False),
            default="upsert",
            help="How to handle existing/missing slugs: upsert, create_only, or update_only.",
        ),
        click.Option(
            ["--as-draft"],
            is_flag=True,
            default=False,
            help="Import all pages as draft so they can be reviewed before publishing.",
        ),
        click.Option(
            ["--dry-run"],
            is_flag=True,
            default=False,
            help="Preview planned changes without writing to the database.",
        ),
        click.Option(
            ["--note"],
            default="",
            help="Optional note stored on automatic pre-import backup snapshots.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        source = Path(str(c.params["source"]))
        raw_bytes = await asyncio.to_thread(_read_bytes_file, source)
        if raw_bytes is None:
            raise click.ClickException(f"Import file not found: {source}")

        mode = str(c.params["mode"]).lower()
        status_policy = "draft" if bool(c.params["as_draft"]) else "preserve"
        dry_run = bool(c.params["dry_run"])
        note = str(c.params["note"]).strip()

        try:
            report = await import_bundle(
                raw_bytes,
                mode=mode,
                status_policy=status_policy,
                dry_run=dry_run,
                note=note,
            )
        except BundleError as exc:
            for err in exc.errors:
                c.error(err)
            return 1

        if report.diffs:
            rows = [
                (
                    diff.slug,
                    diff.action,
                    diff.status,
                    str(diff.block_count),
                    diff.reason or (f"was '{diff.current_title}'" if diff.current_title else ""),
                )
                for diff in report.diffs
            ]
            c.table(("Slug", "Action", "Status", "Blocks", "Details"), rows)

        prefix = "[DRY RUN] " if dry_run else ""
        c.info(
            f"{prefix}created={len(report.created)} updated={len(report.updated)} "
            f"unchanged={len(report.unchanged)} skipped={len(report.skipped)}."
        )
        c.info(
            f"{prefix}synced sections: created={len(report.synced_created)} "
            f"updated={len(report.synced_updated)} skipped={len(report.synced_skipped)}; "
            f"images: added={report.media_added} reused={report.media_reused}."
        )
        for slug in report.homepages:
            c.info(f"{prefix}Page '{slug}' takes over as the homepage.")
        for slug in report.synced_skipped:
            if slug not in report.synced_held:
                c.info(f"Left synced section '{slug}' as it was.")
        for slug in report.synced_held:
            c.info(
                f"{prefix}Did not create synced section '{slug}': a header or footer would show "
                "on live pages at once. Import without --as-draft to add it."
            )
        for slug in report.synced_backups:
            c.info(f"Kept the replaced synced section as '{slug}'.")
        if report.batch_id:
            c.info(
                f"Saved {report.snapshots_created} automatic backup snapshot(s) "
                f"(batch: {report.batch_id}). Roll back with: pages:rollback {report.batch_id}"
            )
        if not dry_run:
            warn_if_the_cache_is_not_shared(c)
        return 0


class ListSnapshotsCommand:
    """List automatic and manual snapshots."""

    name = "pages:snapshots"
    description = "List stored page snapshots for inspection and rollback."
    params = (
        click.Option(["--slug"], default="", help="Filter snapshots by page slug."),
        click.Option(["--batch"], default="", help="Filter snapshots by batch ID."),
        click.Option(["--limit"], type=int, default=30, help="Maximum snapshots to display."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        slug = str(c.params["slug"]).strip() or None
        batch = str(c.params["batch"]).strip() or None
        limit = int(c.params["limit"])
        snaps = await list_snapshots(slug=slug, batch_id=batch, limit=limit)
        if not snaps:
            c.info("No snapshots found.")
            return 0
        rows = [
            (
                str(snap.id),
                snap.batch_id or "-",
                snap.slug,
                snap.reason,
                snap.status,
                str(len(snap.blocks or ())),
                snap.note,
            )
            for snap in snaps
        ]
        c.table(("ID", "Batch", "Slug", "Reason", "Status", "Blocks", "Note"), rows)
        return 0


class CreateSnapshotCommand:
    """Take a manual snapshot of one page or all pages."""

    name = "pages:snapshot"
    description = "Take a manual snapshot of one page (by slug) or all pages (--all)."
    params = (
        click.Argument(["slug"], required=False, default=""),
        click.Option(
            ["--locale"],
            default="",
            help="Page locale tag (defaults to package default_locale).",
        ),
        click.Option(
            ["--all", "all_pages"],
            is_flag=True,
            default=False,
            help="Snapshot every page in the database under one rollback batch.",
        ),
        click.Option(["--note"], default="", help="Optional description for this snapshot."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        all_pages = bool(c.params["all_pages"])
        raw_slug = str(c.params["slug"]).strip()
        note = str(c.params["note"]).strip()

        if all_pages:
            batch_id, snaps = await snapshot_all_pages(note=note or "Manual full-site snapshot")
            if batch_id is None:
                c.info("No pages to snapshot.")
                return 0
            c.info(f"Saved {len(snaps)} snapshot(s) in batch {batch_id}.")
            return 0

        if not raw_slug:
            raise click.ClickException("Provide a page slug or pass --all.")

        settings = services_of(Settings)
        loc = normalize_locale(str(c.params["locale"] or ""), default=settings.default_locale)
        if not is_valid_locale(loc):
            raise click.ClickException(f"Invalid locale {c.params['locale']!r}.")
        slug = normalize_slug(raw_slug)
        async with db.session(read_only=True) as session:
            page = (
                await session.scalars(sa.select(Page).where(Page.locale == loc, Page.slug == slug))
            ).first()
        if page is None:
            c.error(f"No page with slug {slug!r} ({loc}) was found.")
            return 1

        snap = await create_snapshot(page.id, note=note or "Manual snapshot")
        c.info(f"Saved snapshot #{snap.id} for '{page.title}' ({page.slug}, {page.locale}).")
        return 0


class RollbackSnapshotCommand:
    """Roll back one snapshot (by numeric ID) or an entire batch (by batch ID)."""

    name = "pages:rollback"
    description = "Restore a single snapshot ID or an entire import/backup batch ID."
    params = (click.Argument(["target"]),)

    async def handle(self, c: ConsoleContext) -> int:
        target = str(c.params["target"]).strip()
        try:
            if target.isascii() and target.isdigit():
                snapshot_id = int(target)
                if snapshot_id <= 0 or snapshot_id > (1 << 63) - 1:
                    c.error(f"Snapshot #{target} was not found.")
                    return 1
                page, safety = await restore_snapshot(snapshot_id)
                extra = f" (safety backup #{safety.id})" if safety is not None else ""
                c.info(f"Restored '{page.title}' ({page.slug}) from snapshot #{target}{extra}.")
                if page.has_unpublished_changes:
                    c.info("It is live and has unpublished changes: publish to show them.")
                elif not page.is_published:
                    c.info("It is a draft: publish to put it online.")
                warn_if_the_cache_is_not_shared(c)
                return 0

            report = await restore_batch(target)
            extra = f" (safety batch {report.safety_batch_id})" if report.safety_batch_id else ""
            slugs_text = ", ".join(report.restored)
            c.info(
                f"Rolled back {len(report.restored)} page(s) from batch {report.batch_id}: "
                f"{slugs_text}{extra}."
            )
            if report.unpublished:
                c.info(f"Live, with unpublished changes: {', '.join(report.unpublished)}.")
            warn_if_the_cache_is_not_shared(c)
            return 0
        except (NotFoundError, SnapshotRestoreError) as exc:
            c.error(str(exc))
            return 1
