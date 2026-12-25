"""CLI commands for listing, creating, publishing, and unpublishing pages."""

from __future__ import annotations

import copy

import click
import sqlalchemy as sa
from karu import dates, db, services_of
from karu.console import ConsoleContext
from karu.db import UniqueViolationError

from karu_pages.blocks import (
    filter_known_blocks,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    validate_blocks,
)
from karu_pages.caching import forget_page_cache
from karu_pages.chrome_cache import bump_chrome_cache_generation
from karu_pages.events import PagePublished, PageSaved, PageUnpublished, emit
from karu_pages.models import Page
from karu_pages.redirects import clear_redirect_for_slug
from karu_pages.settings import Settings
from karu_pages.snapshots import record_snapshot


def _resolve_cli_locale(raw: object, settings: Settings) -> str:
    loc = normalize_locale(str(raw or ""), default=settings.default_locale)
    if not is_valid_locale(loc):
        raise click.ClickException(f"Invalid locale {raw!r}.")
    return loc


class ListPagesCommand:
    """List all pages in the database."""

    name = "pages:list"
    description = "List all pages managed by karu-pages."

    async def handle(self, c: ConsoleContext) -> int:
        async with db.session(read_only=True) as session:
            items = list(
                (
                    await session.scalars(
                        sa.select(Page).order_by(Page.updated_at.desc(), Page.id.desc())
                    )
                ).all()
            )
        if not items:
            c.info("No pages yet. Create one with: pages:create <slug>")
            return 0
        rows = [
            (
                str(item.id),
                item.locale,
                item.slug,
                item.title,
                item.status,
                str(len(item.blocks or ())),
            )
            for item in items
        ]
        c.table(("ID", "Locale", "Slug", "Title", "Status", "Blocks"), rows)
        return 0


class CreatePageCommand:
    """Create a new page from the command line."""

    name = "pages:create"
    description = "Create a new page with an optional starter preset."
    params = (
        click.Argument(["slug"]),
        click.Option(["--title"], default="", help="Page title (defaults to humanized slug)."),
        click.Option(
            ["--locale"],
            default="",
            help="Page locale tag (defaults to package default_locale).",
        ),
        click.Option(
            ["--preset"],
            default="blank",
            help="Starter preset name (including presets registered by other packages).",
        ),
        click.Option(["--publish"], is_flag=True, default=False, help="Publish immediately."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        settings = services_of(Settings)
        slug = normalize_slug(str(c.params["slug"]))
        if not is_valid_slug(slug):
            raise click.ClickException(f"Invalid slug {c.params['slug']!r}.")
        loc = _resolve_cli_locale(c.params["locale"], settings)
        title = str(c.params["title"]).strip() or slug.replace("-", " ").title()
        if len(title) > 255:
            raise click.ClickException("Title cannot exceed 255 characters.")
        preset_name = str(c.params["preset"]).strip()
        should_publish = bool(c.params["publish"])

        preset = settings.get_preset(preset_name)
        if preset is None:
            available = ", ".join(p.name for p in settings.presets) or "none"
            raise click.ClickException(
                f"Unknown preset {preset_name!r}. Available presets: {available}."
            )
        registry = settings.registry
        raw_preset = preset.blocks()
        filtered = filter_known_blocks(raw_preset, registry)
        blocks = validate_blocks(filtered, registry)

        page = Page(
            title=title,
            slug=slug,
            locale=loc,
            status="published" if should_publish else "draft",
            blocks=blocks,
            published_title=title if should_publish else None,
            published_description="" if should_publish else None,
            published_og_image="" if should_publish else None,
            published_blocks=copy.deepcopy(blocks) if should_publish else None,
            published_at=dates.now() if should_publish else None,
        )
        try:
            async with db.session() as session:
                session.add(page)
                await session.flush()
                await clear_redirect_for_slug(session, locale=loc, slug=slug)
        except UniqueViolationError as exc:
            raise click.ClickException(
                f"A page with slug {slug!r} ({loc}) already exists."
            ) from exc
        await forget_page_cache(page.slug, page.locale)
        await bump_chrome_cache_generation()
        await emit(
            PageSaved(
                page_id=page.id,
                slug=page.slug,
                locale=page.locale,
                status=page.status,
                version=page.version,
            )
        )
        if should_publish:
            await emit(PagePublished(page.id, page.slug, page.locale))
        c.info(f"Created page '{title}' ({slug}, {loc}) [{page.status}].")
        return 0


class PublishPageCommand:
    """Publish a page by slug."""

    name = "pages:publish"
    description = "Publish a page so it is visible on its public URL."
    params = (
        click.Argument(["slug"]),
        click.Option(
            ["--locale"],
            default="",
            help="Page locale tag (defaults to package default_locale).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        slug = normalize_slug(str(c.params["slug"]))
        settings = services_of(Settings)
        loc = _resolve_cli_locale(c.params["locale"], settings)
        async with db.session() as session:
            page = (
                await session.scalars(sa.select(Page).where(Page.locale == loc, Page.slug == slug))
            ).first()
            if page is None:
                c.error(f"No page with slug {slug!r} ({loc}) was found.")
                return 1
            if page.status != "published" or page.has_unpublished_changes:
                await record_snapshot(
                    session,
                    page,
                    reason="before_publish",
                    max_snapshots=settings.max_snapshots_per_page,
                )
            page.status = "published"
            page.published_at = dates.now()
            page.published_title = page.title
            page.published_description = page.description
            page.published_og_image = page.og_image
            page.published_blocks = copy.deepcopy(page.blocks or [])
            page.publish_at = None
            page.version = (page.version or 1) + 1
        await forget_page_cache(page.slug, page.locale)
        await bump_chrome_cache_generation()
        await emit(PagePublished(page.id, page.slug, page.locale))
        c.info(f"Published '{page.title}' ({page.slug}, {page.locale}).")
        return 0


class UnpublishPageCommand:
    """Move a published page back to draft."""

    name = "pages:unpublish"
    description = "Unpublish a page and return it to draft status."
    params = (
        click.Argument(["slug"]),
        click.Option(
            ["--locale"],
            default="",
            help="Page locale tag (defaults to package default_locale).",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        slug = normalize_slug(str(c.params["slug"]))
        settings = services_of(Settings)
        loc = _resolve_cli_locale(c.params["locale"], settings)
        async with db.session() as session:
            page = (
                await session.scalars(sa.select(Page).where(Page.locale == loc, Page.slug == slug))
            ).first()
            if page is None:
                c.error(f"No page with slug {slug!r} ({loc}) was found.")
                return 1
            if page.status != "draft":
                await record_snapshot(
                    session,
                    page,
                    reason="before_unpublish",
                    max_snapshots=settings.max_snapshots_per_page,
                )
            page.status = "draft"
            page.published_title = None
            page.published_description = None
            page.published_og_image = None
            page.published_blocks = None
            page.unpublish_at = None
            page.version = (page.version or 1) + 1
        await forget_page_cache(page.slug, page.locale)
        await bump_chrome_cache_generation()
        await emit(PageUnpublished(page.id, page.slug, page.locale))
        c.info(f"Unpublished '{page.title}' ({page.slug}, {page.locale}).")
        return 0
