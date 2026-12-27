"""What ``karu-content`` registers on a Karu application."""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from dataclasses import dataclass, field
from operator import attrgetter
from pathlib import Path

from karu import Brand, Registrar, require_app
from karu.mail import Address
from karu.rate import Throttle
from karu.schedule import Schedule
from karu.session import StartSession
from karu_pages import PagesPackage
from karu_pages import extend as extend_pages
from karu_pages.blocks import is_valid_locale, normalize_locale

from karu_content.collections import Collection, default_collections
from karu_content.commands import (
    CreateSnapshotCommand,
    ListEntriesCommand,
    ListSnapshotsCommand,
    ListSubscribersCommand,
    PublishEntryCommand,
    RollbackSnapshotCommand,
    ScheduleRunContentCommand,
    SendIssueCommand,
    SyncContentCommand,
)
from karu_content.migrations import MIGRATIONS
from karu_content.newsletter import send_newsletter_issue
from karu_content.pages_components import content_page_components
from karu_content.routes import routes_at
from karu_content.rules import Rule, ability, no_one
from karu_content.scheduling import run_scheduled_publications
from karu_content.settings import Settings
from karu_content.sitemap import sitemap_entries

_HERE = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class ContentPackage:
    """Add with ``Options(packages=(ContentPackage(can_edit=...),))``.

    Bundles ``PagesPackage`` via ``r.packages(...)`` when not already registered so every
    entry can be authored either in Markdown (including synced ``.md`` files) or visually
    with inline ``karu-pages`` blocks.
    """

    can_edit: Rule = no_one
    """Who may open the Content Studio and manage entries/newsletters. By default nobody."""

    editor_path: str = "/content-studio"
    """Base URL path for the Content Studio."""

    collections: Sequence[Collection] = field(default_factory=default_collections)
    """Configured content collections (default: ``articles`` and ``news``)."""

    content_dir: Path | None = None
    """Optional directory containing ``<collection>/*.md`` files for ``content:sync``."""

    default_locale: str = "en"
    """Default locale tag assigned to new entries."""

    per_page: int = 12
    """Default entries per page on public collection listings."""

    feed_limit: int = 20
    """Maximum entries included in RSS 2.0 and Atom 1.0 feeds."""

    cache_ttl: int = 300
    """Public page and feed cache TTL in seconds via ``karu.cache`` (``0`` disables caching)."""

    max_snapshots_per_entry: int = 50
    """Automatic revision retention cap per entry (``0`` keeps all snapshots indefinitely)."""

    enable_newsletter: bool = True
    """Enable public newsletter signups, double opt-in, unsubscribe, and issue sending."""

    newsletter_path: str = "/newsletter"
    """Public URL prefix for newsletter subscribe/confirm/unsubscribe routes."""

    require_double_opt_in: bool = True
    """Send a signed confirmation link before activating new subscribers."""

    subscribe_throttle: Throttle | None = field(
        default_factory=lambda: Throttle(
            10, 600, prefix="karu-content-subscribe", key_fn=attrgetter("ip_network")
        )
    )
    """Per-network rate limit on public newsletter signups (``None`` disables throttling)."""

    from_email: str | None = None
    """Optional sender address for newsletter emails (defaults to ``MAIL_FROM_ADDRESS``)."""

    from_name: str = ""
    """Optional sender display name for newsletter emails."""

    session: StartSession = field(default_factory=StartSession)
    """Pass your app's ``StartSession`` if it uses a custom store or cookie settings."""

    brand: Brand | None = None
    """Optional ``karu.Brand`` override (defaults to the app's ``Options(brand=...)``)."""

    def register(self, r: Registrar) -> None:
        problems: list[Exception] = []
        editor_prefix = _normalize_prefix(self.editor_path, "editor_path", problems)
        nl_prefix = _normalize_prefix(self.newsletter_path, "newsletter_path", problems)

        if not self.collections:
            problems.append(ValueError("ContentPackage requires at least one Collection."))
        if self.per_page < 1 or self.per_page > 100:
            problems.append(ValueError("ContentPackage per_page must be between 1 and 100."))
        if self.feed_limit < 1 or self.feed_limit > 100:
            problems.append(ValueError("ContentPackage feed_limit must be between 1 and 100."))
        if self.cache_ttl < 0:
            problems.append(ValueError("ContentPackage cache_ttl must be >= 0."))
        if self.max_snapshots_per_entry < 0:
            problems.append(ValueError("ContentPackage max_snapshots_per_entry must be >= 0."))
        if self.from_email is not None:
            try:
                Address(self.from_email, self.from_name)
            except ValueError as exc:
                problems.append(
                    ValueError(
                        f"ContentPackage from_email/from_name "
                        f"({self.from_email!r}, {self.from_name!r}) is invalid: {exc}"
                    )
                )
        clean_locale = normalize_locale(self.default_locale, default="")
        if not is_valid_locale(clean_locale):
            problems.append(
                ValueError(f"ContentPackage default_locale {self.default_locale!r} is invalid.")
            )

        seen_slugs: set[str] = set()
        seen_paths: set[str] = set()
        if editor_prefix is not None:
            seen_paths.add(editor_prefix)
        if self.enable_newsletter and nl_prefix is not None:
            if nl_prefix in seen_paths:
                problems.append(
                    ValueError(f"ContentPackage newsletter_path collides with {nl_prefix!r}.")
                )
            seen_paths.add(nl_prefix)

        for col in self.collections:
            col.validate_definition(problems)
            if col.slug in seen_slugs:
                problems.append(ValueError(f"Duplicate Collection slug {col.slug!r}."))
            seen_slugs.add(col.slug)
            if col.resolved_path in seen_paths:
                problems.append(
                    ValueError(
                        f"Collection {col.slug!r} path {col.resolved_path!r} collides with another "
                        "ContentPackage path."
                    )
                )
            seen_paths.add(col.resolved_path)

        if problems or editor_prefix is None or nl_prefix is None:
            r.problems.extend(problems)
            return

        cols = tuple(self.collections)
        r.packages(PagesPackage(can_edit=self.can_edit, session=self.session), fallback=True)
        col_options = tuple((c.slug, c.label) for c in cols)
        extend_pages(r).component(*content_page_components(col_options)).sitemap(sitemap_entries)

        settings = Settings(
            can_edit=ability(self.can_edit),
            editor_path=editor_prefix,
            collections=cols,
            collections_by_slug={c.slug: c for c in cols},
            content_dir=self.content_dir,
            default_locale=clean_locale,
            per_page=self.per_page,
            feed_limit=self.feed_limit,
            cache_ttl=self.cache_ttl,
            max_snapshots_per_entry=self.max_snapshots_per_entry,
            enable_newsletter=self.enable_newsletter,
            newsletter_path=nl_prefix,
            require_double_opt_in=self.require_double_opt_in,
            subscribe_throttle=self.subscribe_throttle,
            from_email=self.from_email,
            from_name=self.from_name,
            brand=self.brand,
        )
        r.services(settings)
        r.migrations(*MIGRATIONS)
        r.jobs(send_newsletter_issue)
        r.commands(
            SyncContentCommand(),
            ListEntriesCommand(),
            PublishEntryCommand(),
            ScheduleRunContentCommand(),
            ListSubscribersCommand(),
            SendIssueCommand(),
            ListSnapshotsCommand(),
            CreateSnapshotCommand(),
            RollbackSnapshotCommand(),
        )
        r.schedule(_register_schedule)
        r.views("content", _HERE / "views")
        r.vendor_assets("content", _HERE / "assets")
        r.translations(_HERE / "locales")
        r.bare(
            routes_at(
                editor_prefix,
                cols,
                self.session,
                enable_newsletter=self.enable_newsletter,
                newsletter_path=nl_prefix,
                subscribe_throttle=self.subscribe_throttle,
            )
        )
        r.on_startup(_check_users)


def _check_users() -> None:
    """Fail fast at startup when the host app did not configure ``Options(users=...)``."""
    if require_app("karu_content").users is None:
        raise ValueError(
            "ContentPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )


def _register_schedule(schedule: Schedule) -> None:
    """Schedule publication checks every minute when ``croniter`` is installed."""
    if importlib.util.find_spec("croniter") is None:
        return
    schedule.call(run_scheduled_publications).every_minute().name("content:scheduled-publications")


def _normalize_prefix(raw: str, name: str, problems: list[Exception]) -> str | None:
    cleaned = "/" + raw.strip().strip("/")
    if cleaned == "/":
        problems.append(
            ValueError(f"ContentPackage {name} must be a non-root prefix like '/content-studio'.")
        )
        return None
    return cleaned
