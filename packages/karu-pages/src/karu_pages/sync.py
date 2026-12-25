"""Portable JSON export and transactional import for syncing pages across environments."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from karu import dates, db, services_of
from karu.db import UniqueViolationError

from karu_pages.blocks import (
    BlockValidationError,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    safe_url,
    validate_blocks,
)
from karu_pages.caching import bump_cache_generation
from karu_pages.components import ComponentRegistry
from karu_pages.events import PagesImported, emit
from karu_pages.models import Page
from karu_pages.redirects import clear_redirect_for_slug
from karu_pages.settings import Settings
from karu_pages.snapshots import new_batch_id, prune_snapshots_for_pages, record_snapshot

BUNDLE_FORMAT = "karu-pages"
BUNDLE_VERSION = 1
MAX_IMPORT_PAGES = 500
MAX_IMPORT_BYTES = 10 * 1024 * 1024
IMPORT_MODES = ("upsert", "create_only", "update_only")
STATUS_POLICIES = ("preserve", "draft")


class BundleError(ValueError):
    """Raised when an export/import bundle fails structural or content validation."""

    def __init__(self, message: str, *, errors: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.errors: tuple[str, ...] = tuple(errors) if errors else (message,)


@dataclass(frozen=True, slots=True)
class PageDiff:
    """Planned or applied change for one page inside an import bundle."""

    slug: str
    title: str
    action: str
    status: str
    block_count: int
    current_title: str | None = None
    current_status: str | None = None
    current_block_count: int | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable view of this page diff."""
        return {
            "slug": self.slug,
            "title": self.title,
            "action": self.action,
            "status": self.status,
            "block_count": self.block_count,
            "current_title": self.current_title,
            "current_status": self.current_status,
            "current_block_count": self.current_block_count,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class ImportReport:
    """Outcome of a dry-run preview or transactional bundle import."""

    dry_run: bool
    mode: str
    status_policy: str
    batch_id: str | None
    created: tuple[str, ...]
    updated: tuple[str, ...]
    unchanged: tuple[str, ...]
    skipped: tuple[str, ...]
    snapshots_created: int
    diffs: tuple[PageDiff, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable report for API responses."""
        return {
            "dry_run": self.dry_run,
            "mode": self.mode,
            "status_policy": self.status_policy,
            "batch_id": self.batch_id,
            "created": list(self.created),
            "updated": list(self.updated),
            "unchanged": list(self.unchanged),
            "skipped": list(self.skipped),
            "snapshots_created": self.snapshots_created,
            "diffs": [item.to_dict() for item in self.diffs],
        }


def serialize_page(page: Page) -> dict[str, Any]:
    """Serialize one page to its portable, environment-independent dict form."""
    return {
        "slug": page.slug,
        "locale": page.locale,
        "title": page.title,
        "description": page.description,
        "og_image": page.og_image,
        "noindex": page.noindex,
        "status": page.status,
        "published_at": page.published_at.isoformat() if page.published_at else None,
        "blocks": page.blocks or [],
    }


async def export_bundle(
    *,
    slugs: Sequence[str] | None = None,
    page_id: int | None = None,
    published_only: bool = False,
) -> dict[str, Any]:
    """Export selected (or all) pages into a deterministic, Git-friendly bundle."""
    stmt = sa.select(Page).order_by(Page.locale.asc(), Page.slug.asc(), Page.id.asc())
    if page_id is not None:
        stmt = stmt.where(Page.id == page_id)
    if slugs:
        normalized = [normalize_slug(s) for s in slugs if s.strip()]
        if not normalized:
            return _wrap_bundle([])
        stmt = stmt.where(Page.slug.in_(normalized))
    if published_only:
        stmt = stmt.where(Page.status == "published")

    async with db.session(read_only=True) as session:
        pages = list((await session.scalars(stmt)).all())
    return _wrap_bundle([serialize_page(page) for page in pages])


def dumps_bundle(bundle: Mapping[str, Any]) -> str:
    """Serialize a bundle mapping to readable, diff-friendly JSON with trailing newline."""
    return json.dumps(bundle, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def parse_bundle(
    raw: str | bytes | Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    default_locale: str = "en",
) -> list[dict[str, Any]]:
    """Validate and normalize an import bundle before touching the database."""
    data = _decode_bundle(raw)
    fmt = data.get("format")
    if fmt != BUNDLE_FORMAT:
        raise BundleError(
            f"Unsupported bundle format {fmt!r}. Expected {BUNDLE_FORMAT!r}.",
        )
    version = data.get("version")
    if type(version) is not int or version != BUNDLE_VERSION:
        raise BundleError(
            f"Unsupported bundle version {version!r}. Expected {BUNDLE_VERSION}.",
        )
    raw_pages = data.get("pages")
    if not isinstance(raw_pages, list):
        raise BundleError("Bundle 'pages' must be a list of page objects.")
    if len(raw_pages) > MAX_IMPORT_PAGES:
        raise BundleError(f"A bundle can contain at most {MAX_IMPORT_PAGES} pages.")

    errors: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []

    for index, entry in enumerate(raw_pages):
        label = f"pages[{index}]"
        if not isinstance(entry, Mapping):
            errors.append(f"{label}: page entry must be a JSON object.")
            continue

        raw_slug_val = entry.get("slug")
        if not isinstance(raw_slug_val, str):
            errors.append(f"{label}: slug must be a non-empty string.")
            continue
        raw_slug = raw_slug_val.strip()
        slug = normalize_slug(raw_slug)
        if not is_valid_slug(slug):
            errors.append(f"{label}: invalid slug {raw_slug!r}.")
            continue

        raw_loc = entry.get("locale")
        if raw_loc is None:
            loc = default_locale
        elif isinstance(raw_loc, str):
            loc = normalize_locale(raw_loc, default=default_locale)
        else:
            errors.append(f"{label} ({slug}): locale must be a string.")
            continue
        if not is_valid_locale(loc):
            errors.append(f"{label} ({slug}): invalid locale {raw_loc!r}.")
            continue

        key = (loc, slug)
        if key in seen_keys:
            errors.append(f"{label}: duplicate slug {slug!r} in bundle.")
            continue
        seen_keys.add(key)

        raw_title_val = entry.get("title")
        if not isinstance(raw_title_val, str):
            errors.append(f"{label} ({slug}): title must be a non-empty string.")
            continue
        title = raw_title_val.strip()
        if not title or len(title) > 255:
            errors.append(f"{label} ({slug}): title must be between 1 and 255 characters.")
            continue

        raw_desc_val = entry.get("description")
        if raw_desc_val is None:
            description = ""
        elif isinstance(raw_desc_val, str):
            description = raw_desc_val.strip()
        else:
            errors.append(f"{label} ({slug}): description must be a string.")
            continue
        if len(description) > 500:
            errors.append(f"{label} ({slug}): description cannot exceed 500 characters.")
            continue

        raw_og = entry.get("og_image")
        if raw_og is None:
            og_image = ""
        elif isinstance(raw_og, str):
            checked_og = safe_url(raw_og)
            if checked_og is None or len(checked_og) > 500:
                errors.append(f"{label} ({slug}): og_image must be a safe URL.")
                continue
            og_image = checked_og
        else:
            errors.append(f"{label} ({slug}): og_image must be a string.")
            continue

        noindex = bool(entry.get("noindex", False))

        raw_status_val = entry.get("status", "draft")
        if not isinstance(raw_status_val, str):
            errors.append(f"{label} ({slug}): status must be 'draft' or 'published'.")
            continue
        status = raw_status_val.strip().lower()
        if status not in ("draft", "published"):
            errors.append(f"{label} ({slug}): status must be 'draft' or 'published'.")
            continue

        published_at, dt_err = _parse_optional_datetime(entry.get("published_at"))
        if dt_err is not None:
            errors.append(f"{label} ({slug}): {dt_err}")
            continue

        raw_blocks = entry.get("blocks", [])
        try:
            validated_blocks = validate_blocks(raw_blocks, registry)
        except BlockValidationError as exc:
            errors.append(f"{label} ({slug}): {exc}")
            continue

        parsed.append(
            {
                "slug": slug,
                "locale": loc,
                "title": title,
                "description": description,
                "og_image": og_image,
                "noindex": noindex,
                "status": status,
                "published_at": published_at,
                "blocks": validated_blocks,
            }
        )

    if errors:
        raise BundleError(
            f"Import bundle failed validation with {len(errors)} error(s).",
            errors=errors,
        )
    return parsed


async def import_bundle(
    raw: str | bytes | Mapping[str, Any],
    *,
    mode: str = "upsert",
    status_policy: str = "preserve",
    dry_run: bool = False,
    note: str = "",
    actor_id: str | None = None,
    registry: ComponentRegistry | None = None,
) -> ImportReport:
    """Import pages from a bundle with dry-run diffing and automatic pre-import snapshots."""
    if mode not in IMPORT_MODES:
        raise BundleError(f"Unknown import mode {mode!r}. Expected one of {IMPORT_MODES}.")
    if status_policy not in STATUS_POLICIES:
        raise BundleError(
            f"Unknown status policy {status_policy!r}. Expected one of {STATUS_POLICIES}."
        )

    settings = services_of(Settings)
    active_registry = registry if registry is not None else settings.registry
    entries = parse_bundle(raw, active_registry, default_locale=settings.default_locale)
    if not entries:
        return ImportReport(
            dry_run=dry_run,
            mode=mode,
            status_policy=status_policy,
            batch_id=None,
            created=(),
            updated=(),
            unchanged=(),
            skipped=(),
            snapshots_created=0,
            diffs=(),
        )

    slugs = [entry["slug"] for entry in entries]
    if dry_run:
        async with db.session(read_only=True) as session:
            existing_by_key = await _load_existing_by_key(session, slugs)
        return _plan_report(
            entries,
            existing_by_key,
            mode=mode,
            status_policy=status_policy,
            dry_run=True,
            batch_id=None,
            snapshots_created=0,
        )

    now = dates.now()
    snap_note = note.strip() or "Auto-snapshot before import"
    try:
        async with db.session() as session:
            existing_by_key = await _load_existing_by_key(session, slugs)
            planned = _plan_report(
                entries,
                existing_by_key,
                mode=mode,
                status_policy=status_policy,
                dry_run=False,
                batch_id=None,
                snapshots_created=0,
            )
            batch_id = new_batch_id("imp") if planned.updated else None
            snapshots_created = 0
            snapshotted_page_ids: list[int] = []

            for entry, diff in zip(entries, planned.diffs, strict=True):
                key = (entry["locale"], entry["slug"])
                target_status = _effective_status(entry["status"], status_policy)
                target_published_at = _effective_published_at(
                    target_status,
                    entry["published_at"],
                    existing_by_key.get(key),
                    now=now,
                )
                is_pub = target_status == "published"

                if diff.action == "update":
                    page = existing_by_key[key]
                    await record_snapshot(
                        session,
                        page,
                        reason="before_import",
                        note=snap_note,
                        batch_id=batch_id,
                        author_id=actor_id,
                        max_snapshots=settings.max_snapshots_per_page,
                        flush=False,
                        prune=False,
                    )
                    snapshots_created += 1
                    snapshotted_page_ids.append(page.id)
                    page.title = entry["title"]
                    page.description = entry["description"]
                    page.og_image = entry["og_image"]
                    page.noindex = entry["noindex"]
                    page.status = target_status
                    page.blocks = entry["blocks"]
                    page.published_at = target_published_at
                    page.published_title = entry["title"] if is_pub else None
                    page.published_description = entry["description"] if is_pub else None
                    page.published_og_image = entry["og_image"] if is_pub else None
                    page.published_blocks = copy.deepcopy(entry["blocks"]) if is_pub else None
                    page.version = (page.version or 1) + 1
                elif diff.action == "create":
                    session.add(
                        Page(
                            title=entry["title"],
                            slug=entry["slug"],
                            locale=entry["locale"],
                            description=entry["description"],
                            og_image=entry["og_image"],
                            noindex=entry["noindex"],
                            status=target_status,
                            blocks=entry["blocks"],
                            published_title=entry["title"] if is_pub else None,
                            published_description=entry["description"] if is_pub else None,
                            published_og_image=entry["og_image"] if is_pub else None,
                            published_blocks=copy.deepcopy(entry["blocks"]) if is_pub else None,
                            published_at=target_published_at,
                            author_id=actor_id,
                        )
                    )
                    await clear_redirect_for_slug(
                        session, locale=entry["locale"], slug=entry["slug"]
                    )

            await session.flush()
            if snapshotted_page_ids and settings.max_snapshots_per_page > 0:
                await prune_snapshots_for_pages(
                    session, snapshotted_page_ids, keep=settings.max_snapshots_per_page
                )
    except UniqueViolationError as exc:
        raise BundleError("Import conflicted with a concurrent page change; please retry.") from exc

    if planned.created or planned.updated:
        await bump_cache_generation()
        await emit(
            PagesImported(
                created=planned.created,
                updated=planned.updated,
                skipped=planned.skipped,
                batch_id=batch_id,
                actor_id=actor_id,
            )
        )

    return ImportReport(
        dry_run=False,
        mode=mode,
        status_policy=status_policy,
        batch_id=batch_id,
        created=planned.created,
        updated=planned.updated,
        unchanged=planned.unchanged,
        skipped=planned.skipped,
        snapshots_created=snapshots_created,
        diffs=planned.diffs,
    )


def _wrap_bundle(pages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "exported_at": dates.now().isoformat(),
        "pages": pages,
    }


def _decode_bundle(raw: str | bytes | Mapping[str, Any]) -> Mapping[str, Any]:
    if isinstance(raw, Mapping):
        return raw
    encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
    if len(encoded) > MAX_IMPORT_BYTES:
        raise BundleError(f"Import payload exceeds the {MAX_IMPORT_BYTES // (1024 * 1024)} MB cap.")
    try:
        decoded = json.loads(encoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError(f"Import file is not valid UTF-8 JSON: {exc}") from exc
    if not isinstance(decoded, Mapping):
        raise BundleError("Import bundle must be a JSON object.")
    return decoded


def _parse_optional_datetime(raw: Any) -> tuple[datetime | None, str | None]:  # noqa: ANN401
    if raw is None or raw == "":
        return None, None
    if not isinstance(raw, str):
        return None, "published_at must be an ISO-8601 timestamp string or null."
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, f"published_at {raw!r} is not a valid ISO-8601 timestamp."
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed, None


async def _load_existing_by_key(
    session: Any,  # noqa: ANN401 - SQLAlchemy AsyncSession
    slugs: Sequence[str],
) -> dict[tuple[str, str], Page]:
    rows = list((await session.scalars(sa.select(Page).where(Page.slug.in_(slugs)))).all())
    return {(page.locale, page.slug): page for page in rows}


def _effective_status(incoming: str, status_policy: str) -> str:
    return "draft" if status_policy == "draft" else incoming


def _effective_published_at(
    target_status: str,
    incoming_published_at: datetime | None,
    existing: Page | None,
    *,
    now: datetime,
) -> datetime | None:
    if target_status != "published":
        return existing.published_at if existing is not None else incoming_published_at
    if incoming_published_at is not None:
        return incoming_published_at
    if existing is not None and existing.published_at is not None:
        return existing.published_at
    return now


def _page_changed(page: Page, entry: Mapping[str, Any], target_status: str) -> bool:
    return (
        page.title != entry["title"]
        or page.description != entry["description"]
        or page.og_image != entry["og_image"]
        or page.noindex != entry["noindex"]
        or page.status != target_status
        or (page.blocks or []) != entry["blocks"]
    )


def _plan_report(
    entries: Sequence[dict[str, Any]],
    existing_by_key: Mapping[tuple[str, str], Page],
    *,
    mode: str,
    status_policy: str,
    dry_run: bool,
    batch_id: str | None,
    snapshots_created: int,
) -> ImportReport:
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    skipped: list[str] = []
    diffs: list[PageDiff] = []

    for entry in entries:
        slug, title, blocks = entry["slug"], entry["title"], entry["blocks"]
        target_status = _effective_status(entry["status"], status_policy)
        existing = existing_by_key.get((entry["locale"], slug))

        if existing is None:
            if mode == "update_only":
                bucket, action, reason = (
                    skipped,
                    "skip",
                    "Page does not exist in target environment",
                )
            else:
                bucket, action, reason = created, "create", ""
        elif mode == "create_only":
            bucket, action, reason = skipped, "skip", "Page already exists"
        elif not _page_changed(existing, entry, target_status):
            bucket, action, reason = unchanged, "unchanged", "Already matches bundle"
        else:
            bucket, action, reason = updated, "update", ""

        bucket.append(slug)
        diffs.append(
            PageDiff(
                slug=slug,
                title=title,
                action=action,
                status=target_status,
                block_count=len(blocks),
                current_title=existing.title if existing is not None else None,
                current_status=existing.status if existing is not None else None,
                current_block_count=len(existing.blocks or ()) if existing is not None else 0,
                reason=reason,
            )
        )

    return ImportReport(
        dry_run=dry_run,
        mode=mode,
        status_policy=status_policy,
        batch_id=batch_id,
        created=tuple(created),
        updated=tuple(updated),
        unchanged=tuple(unchanged),
        skipped=tuple(skipped),
        snapshots_created=snapshots_created,
        diffs=tuple(diffs),
    )
