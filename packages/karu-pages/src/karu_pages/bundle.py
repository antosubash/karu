"""The bundle format of export and import: its limits, and the checks made before writing."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from karu import dates, services_of

from karu_pages.blocks import (
    BlockValidationError,
    is_valid_locale,
    is_valid_slug,
    normalize_locale,
    normalize_slug,
    references_section,
    safe_url,
    validate_blocks,
)
from karu_pages.bundle_media import BundleMedia, is_media_url
from karu_pages.chrome_sync import (
    MAX_IMPORT_CHROME,
    MAX_IMPORT_MENUS,
    parse_bundle_chrome,
    parse_page_chrome_refs,
)
from karu_pages.components import ComponentRegistry
from karu_pages.media import sniff_image_kind
from karu_pages.settings import Settings

BUNDLE_FORMAT = "karu-pages"
BUNDLE_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)
MAX_IMPORT_PAGES = 500
MAX_IMPORT_SYNCED = 500
MAX_IMPORT_MEDIA = 1000
# Images are inside the bundle. The web import is also held to the server's body limit.
MAX_IMPORT_BYTES = 100 * 1024 * 1024


class BundleError(ValueError):
    """Raised when an export/import bundle fails structural or content validation."""

    def __init__(self, message: str, *, errors: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.errors: tuple[str, ...] = tuple(errors) if errors else (message,)


@dataclass(frozen=True, slots=True)
class SiteBundle:
    """What a checked bundle holds."""

    pages: list[dict[str, Any]]
    synced_blocks: list[dict[str, Any]]
    media: list[BundleMedia]
    menus: list[dict[str, Any]] = field(default_factory=list)
    chrome: list[dict[str, Any]] = field(default_factory=list)


def dumps_bundle(bundle: Mapping[str, Any]) -> str:
    """Serialize a bundle mapping to readable, diff-friendly JSON with trailing newline."""
    return json.dumps(bundle, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def parse_bundle(
    raw: str | bytes | Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    default_locale: str = "en",
) -> list[dict[str, Any]]:
    """Validate and normalize the pages of an import bundle before touching the database."""
    return parse_site(raw, registry, default_locale=default_locale).pages


def parse_site(
    raw: str | bytes | Mapping[str, Any],
    registry: ComponentRegistry,
    *,
    default_locale: str = "en",
) -> SiteBundle:
    """Validate and normalize a whole bundle: pages, synced sections and media."""
    data = _decode_bundle(raw)
    fmt = data.get("format")
    if fmt != BUNDLE_FORMAT:
        raise BundleError(
            f"Unsupported bundle format {fmt!r}. Expected {BUNDLE_FORMAT!r}.",
        )
    version = data.get("version")
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise BundleError(
            f"Unsupported bundle version {version!r}. Expected one of {SUPPORTED_VERSIONS}.",
        )
    raw_pages = data.get("pages")
    if not isinstance(raw_pages, list):
        raise BundleError("Bundle 'pages' must be a list of page objects.")
    if len(raw_pages) > MAX_IMPORT_PAGES:
        raise BundleError(f"A bundle can contain at most {MAX_IMPORT_PAGES} pages.")

    errors: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    homepages: set[str] = set()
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

        canonical_url = None
        if entry.get("canonical_url") is not None:
            canonical_url = safe_url(str(entry["canonical_url"]))
            if canonical_url is None or len(canonical_url) > 500:
                errors.append(f"{label} ({slug}): canonical_url must be a safe URL.")
                continue
        is_homepage = entry.get("is_homepage")
        if is_homepage:
            if loc in homepages:
                errors.append(f"{label} ({slug}): a second homepage for the language {loc!r}.")
                continue
            homepages.add(loc)

        chrome_refs, refs_ok = parse_page_chrome_refs(entry, label=label, slug=slug, errors=errors)
        if not refs_ok:
            continue

        parsed.append(
            {
                # None where the bundle says nothing, as version 1 ones: what is there stays.
                "canonical_url": canonical_url,
                "is_homepage": None if is_homepage is None else bool(is_homepage),
                **chrome_refs,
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

    synced = _parse_synced(data.get("synced_blocks", []), registry, errors)
    media = _parse_media(data.get("media", []), errors)
    menus, chrome, chrome_errors = parse_bundle_chrome(
        data, registry, default_locale=default_locale
    )
    errors.extend(chrome_errors)
    if errors:
        raise BundleError(
            f"Import bundle failed validation with {len(errors)} error(s).",
            errors=errors,
        )
    return SiteBundle(pages=parsed, synced_blocks=synced, media=media, menus=menus, chrome=chrome)


def _parse_synced(
    raw: Any,  # noqa: ANN401
    registry: ComponentRegistry,
    errors: list[str],
) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > MAX_IMPORT_SYNCED:
        errors.append(f"synced_blocks must be a list of at most {MAX_IMPORT_SYNCED} entries.")
        return []
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        label = f"synced_blocks[{index}]"
        if not isinstance(entry, Mapping):
            errors.append(f"{label}: entry must be a JSON object.")
            continue
        slug = normalize_slug(str(entry.get("slug") or ""))
        name = str(entry.get("name") or "").strip()
        description = str(entry.get("description") or "").strip()
        if not is_valid_slug(slug) or "/" in slug or slug in seen:
            errors.append(f"{label}: invalid or duplicate slug {slug!r}.")
            continue
        seen.add(slug)
        if not name or len(name) > 160 or len(description) > 500:
            errors.append(f"{label} ({slug}): name or description has the wrong length.")
            continue
        try:
            blocks = validate_blocks(entry.get("blocks", []), registry)
        except BlockValidationError as exc:
            errors.append(f"{label} ({slug}): {exc}")
            continue
        if references_section(blocks, slug):
            errors.append(f"{label} ({slug}): a synced section cannot embed itself.")
            continue
        parsed.append({"slug": slug, "name": name, "description": description, "blocks": blocks})
    return parsed


def _parse_media(raw: Any, errors: list[str]) -> list[BundleMedia]:  # noqa: ANN401
    if not isinstance(raw, list) or len(raw) > MAX_IMPORT_MEDIA:
        errors.append(f"media must be a list of at most {MAX_IMPORT_MEDIA} entries.")
        return []
    if not raw:
        return []
    limit = services_of(Settings).max_upload_bytes
    parsed: list[BundleMedia] = []
    for index, entry in enumerate(raw):
        label = f"media[{index}]"
        urls = entry.get("urls") if isinstance(entry, Mapping) else None
        if not isinstance(urls, list) or not all(is_media_url(url) for url in urls):
            errors.append(f"{label}: urls must list the addresses of the image.")
            continue
        try:
            data = base64.b64decode(str(entry.get("data") or ""), validate=True)
        except ValueError:
            errors.append(f"{label}: data is not valid base64.")
            continue
        if not data or len(data) > limit or sniff_image_kind(data) is None:
            errors.append(f"{label}: data must be a PNG, JPEG, GIF or WebP image within the limit.")
            continue
        parsed.append(
            BundleMedia(
                urls=tuple(urls),
                filename=str(entry.get("filename") or "")[:255],
                alt=str(entry.get("alt") or "")[:255],
                data=data,
            )
        )
    return parsed


def over_import_limits(bundle: Mapping[str, Any]) -> list[tuple[str, int, int]]:
    """Return the lists of ``bundle`` that are longer than an import takes.

    Each is given as its key, its length and the limit.
    """
    limits = (
        ("pages", MAX_IMPORT_PAGES),
        ("synced_blocks", MAX_IMPORT_SYNCED),
        ("media", MAX_IMPORT_MEDIA),
        ("menus", MAX_IMPORT_MENUS),
        ("chrome", MAX_IMPORT_CHROME),
    )
    return [(key, len(bundle[key]), limit) for key, limit in limits if len(bundle[key]) > limit]


def import_limit_warnings(bundle: Mapping[str, Any], *, size: int) -> list[str]:
    """Say what of an exported ``bundle`` of ``size`` bytes is more than an import takes."""
    labels = {
        "synced_blocks": "synced sections",
        "media": "images",
        "chrome": "headers and footers",
    }
    warnings = [
        f"Too large to import: {count} {labels.get(key, key)}, but an import takes at most {limit}."
        for key, count, limit in over_import_limits(bundle)
    ]
    if size > MAX_IMPORT_BYTES:
        cap = MAX_IMPORT_BYTES // (1024 * 1024)
        warnings.append(f"Too large to import: the bundle is over the {cap} MB cap.")
    return warnings


def wrap_bundle(
    pages: list[dict[str, Any]],
    synced_blocks: list[dict[str, Any]] | None = None,
    media: list[dict[str, Any]] | None = None,
    menus: list[dict[str, Any]] | None = None,
    chrome: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a bundle of the current version."""
    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "exported_at": dates.now().isoformat(),
        "pages": pages,
        "synced_blocks": synced_blocks or [],
        "menus": menus or [],
        "chrome": chrome or [],
        "media": media or [],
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
