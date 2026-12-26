"""What ``karu-pages`` registers on a Karu application."""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from dataclasses import dataclass, field
from operator import attrgetter
from pathlib import Path

from karu import Registrar, require_app, services_of
from karu.mail import Address
from karu.rate import Throttle
from karu.schedule import Schedule
from karu.session import StartSession

from karu_pages.blocks import is_valid_locale, normalize_locale
from karu_pages.builder import PageBuilder, extend
from karu_pages.builtins import builtin_components
from karu_pages.chrome_cache import ChromeCache
from karu_pages.commands import (
    CreatePageCommand,
    ListPagesCommand,
    PublishPageCommand,
    UnpublishPageCommand,
)
from karu_pages.components import Component
from karu_pages.migrations import MIGRATIONS
from karu_pages.presets import builtin_presets
from karu_pages.routes import routes_at
from karu_pages.rules import Rule, ability, no_one
from karu_pages.scheduling import ScheduleRunPagesCommand, run_scheduled_publications
from karu_pages.settings import DEFAULT_ALLOWED_EMBED_HOSTS, Settings
from karu_pages.sync_commands import (
    CreateSnapshotCommand,
    ExportPagesCommand,
    ImportPagesCommand,
    ListSnapshotsCommand,
    RollbackSnapshotCommand,
)

_HERE = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class PagesPackage:
    """Add with ``Options(packages=(PagesPackage(can_edit=...),))``.

    The app needs ``Options(users=ModelUsers(User))``. Other packages and the app's
    ``register(r)`` hook can contribute components, stylesheets, palette icons, and starter
    presets via ``karu_pages.extend(r)`` (or ``karu.builder(r, PageBuilder)``) regardless of
    package registration order.
    """

    can_edit: Rule = no_one
    """Who may open the drag-and-drop builder and edit pages. By default nobody."""

    editor_path: str = "/builder"
    """Base URL path for the visual page builder studio."""

    public_path: str | None = "/pages"
    """Base URL path serving published pages at ``{public_path}/{slug}``, or ``None`` to disable."""

    components: Sequence[Component] = ()
    """Custom components to add to the palette (or override a built-in with the same ``type``)."""

    include_defaults: bool = True
    """Include the built-in responsive components alongside ``components``."""

    public_template: str = "pages::public/page"
    """Jinja2 template used to wrap rendered blocks on public and preview pages."""

    max_snapshots_per_page: int = 50
    """Automatic revision retention cap per page (``0`` keeps all snapshots indefinitely)."""

    media_disk: str | None = None
    """Karu storage disk name for uploaded images (``None`` uses the app's default disk)."""

    max_upload_bytes: int = 5 * 1024 * 1024
    """Maximum uploaded image size in bytes (default 5 MB)."""

    cache_ttl: int = 300
    """Public page cache TTL in seconds via ``karu.cache`` (``0`` disables server-side caching)."""

    chrome_cache_ttl: int | None = None
    """TTL in seconds for cached menus, headers, and footers (``None`` defaults to >= 3600s)."""

    default_locale: str = "en"
    """Default locale tag assigned to new pages and used as public fallback."""

    mount_homepage: bool = False
    """When ``True``, serve the published page flagged ``is_homepage=True`` at ``/``."""

    enable_sitemap: bool = True
    """When ``True`` (and ``public_path`` is set), serve ``{public_path}/sitemap.xml``."""

    allowed_embed_hosts: Sequence[str] = DEFAULT_ALLOWED_EMBED_HOSTS
    """HTTPS hostnames permitted for privacy-enhanced ``video`` iframe embeds."""

    per_page: int = 25
    """Default page size for paginated builder tables."""

    session: StartSession = field(default_factory=StartSession)
    """Pass your app's ``StartSession`` if it uses a custom store or cookie settings."""

    form_throttle: Throttle | None = field(
        default_factory=lambda: Throttle(
            10, 600, prefix="karu-pages-forms", key_fn=attrgetter("ip_network")
        )
    )
    """How often one network may send contact forms: 10 in 10 minutes. ``None`` for no limit."""

    form_notify: str | None = None
    """Email address told about each contact form message. ``None`` tells nobody."""

    def register(self, r: Registrar) -> None:
        problems: list[Exception] = []
        editor_prefix = _normalize_prefix(self.editor_path, "editor_path", problems)
        public_prefix = (
            None
            if self.public_path is None
            else _normalize_prefix(self.public_path, "public_path", problems)
        )
        if (
            editor_prefix is not None
            and public_prefix is not None
            and public_prefix == editor_prefix
        ):
            problems.append(
                ValueError(
                    f"PagesPackage editor_path and public_path cannot both be {editor_prefix!r}."
                )
            )
        if self.max_snapshots_per_page < 0:
            problems.append(ValueError("PagesPackage max_snapshots_per_page must be >= 0."))
        if self.max_upload_bytes <= 0:
            problems.append(ValueError("PagesPackage max_upload_bytes must be > 0."))
        if self.cache_ttl < 0:
            problems.append(ValueError("PagesPackage cache_ttl must be >= 0."))
        if self.chrome_cache_ttl is not None and self.chrome_cache_ttl < 0:
            problems.append(ValueError("PagesPackage chrome_cache_ttl must be >= 0."))
        if self.per_page < 1 or self.per_page > 200:
            problems.append(ValueError("PagesPackage per_page must be between 1 and 200."))
        if self.form_notify is not None:
            try:
                Address(self.form_notify)
            except ValueError:
                problems.append(
                    ValueError(f"PagesPackage form_notify {self.form_notify!r} is not an address.")
                )
        clean_locale = normalize_locale(self.default_locale, default="")
        if not is_valid_locale(clean_locale):
            problems.append(
                ValueError(f"PagesPackage default_locale {self.default_locale!r} is invalid.")
            )

        seen_app: set[str] = set()
        for comp in self.components:
            if comp.type in seen_app:
                problems.append(ValueError(f"Duplicate custom component type {comp.type!r}."))
            seen_app.add(comp.type)

        if problems or editor_prefix is None:
            r.problems.extend(problems)
            return

        page_builder = extend(r)
        page_builder.configure_package(
            defaults=builtin_components(),
            include_defaults=self.include_defaults,
            app_components=self.components,
            default_presets=builtin_presets(),
        )

        embed_hosts = tuple(self.allowed_embed_hosts)
        settings = Settings(
            can_edit=ability(self.can_edit),
            builder=page_builder,
            editor_path=editor_prefix,
            public_path=public_prefix,
            public_template=self.public_template,
            max_snapshots_per_page=self.max_snapshots_per_page,
            media_disk=self.media_disk,
            max_upload_bytes=self.max_upload_bytes,
            cache_ttl=self.cache_ttl,
            chrome_cache_ttl=self.chrome_cache_ttl,
            default_locale=clean_locale,
            mount_homepage=self.mount_homepage,
            enable_sitemap=self.enable_sitemap,
            allowed_embed_hosts=embed_hosts,
            per_page=self.per_page,
            form_throttle=self.form_throttle,
            form_notify=self.form_notify,
        )
        r.services(settings, ChromeCache())
        r.migrations(*MIGRATIONS)
        r.commands(
            ListPagesCommand(),
            CreatePageCommand(),
            PublishPageCommand(),
            UnpublishPageCommand(),
            ExportPagesCommand(),
            ImportPagesCommand(),
            ListSnapshotsCommand(),
            CreateSnapshotCommand(),
            RollbackSnapshotCommand(),
            ScheduleRunPagesCommand(),
        )
        r.schedule(_register_schedule)
        r.views("pages", _HERE / "views")
        r.vendor_assets("pages", _HERE / "assets")
        r.translations(_HERE / "locales")
        r.bare(
            routes_at(
                editor_prefix,
                public_prefix,
                self.session,
                mount_homepage=self.mount_homepage,
                enable_sitemap=self.enable_sitemap,
                allowed_embed_hosts=embed_hosts,
            )
        )
        r.on_startup(_check_users)
        r.on_startup(_finalize_page_builder)


def _check_users() -> None:
    """Fail fast at startup when the host app did not configure ``Options(users=...)``."""
    if require_app("karu_pages").users is None:
        raise ValueError(
            "PagesPackage needs to know the app's users: set Options(users=ModelUsers(User))."
        )


def _register_schedule(schedule: Schedule) -> None:
    """Schedule publication checks every minute when ``croniter`` is installed."""
    if importlib.util.find_spec("croniter") is None:
        return
    schedule.call(run_scheduled_publications).every_minute().name("pages:scheduled-publications")


def _finalize_page_builder() -> None:
    """Validate and freeze all package- and app-registered components before serving requests."""
    services_of(PageBuilder).finalize()


def _normalize_prefix(raw: str, name: str, problems: list[Exception]) -> str | None:
    cleaned = "/" + raw.strip().strip("/")
    if cleaned == "/":
        problems.append(
            ValueError(f"PagesPackage {name} must be a non-root prefix like '/builder'.")
        )
        return None
    return cleaned
