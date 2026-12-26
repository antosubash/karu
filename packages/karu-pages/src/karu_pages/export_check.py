"""What is wrong with an export of the site, said before anyone downloads it."""

from __future__ import annotations

from typing import Any

from karu.i18n import gettext as _
from karu.i18n import gettext_noop

from karu_pages.bundle import MAX_IMPORT_BYTES, over_import_limits
from karu_pages.sync import dumps_bundle, export_bundle

_TOO_MANY = {
    "pages": gettext_noop("{count} pages, but an import takes at most {limit}."),
    "synced_blocks": gettext_noop("{count} synced sections, but an import takes at most {limit}."),
    "media": gettext_noop("{count} images, but an import takes at most {limit}."),
    "menus": gettext_noop("{count} menus, but an import takes at most {limit}."),
    "chrome": gettext_noop("{count} headers and footers, but an import takes at most {limit}."),
}


async def export_problems() -> list[str]:
    """Say what the two exports of the site leave out, and what an import would refuse.

    No image file is read, so a page can ask on each visit.
    """
    problems: list[str] = []
    for published_only in (False, True):
        bundle = await export_bundle(published_only=published_only, read_images=False)
        problems += _problems_of(bundle)
    return list(dict.fromkeys(problems))


def _problems_of(bundle: dict[str, Any]) -> list[str]:
    problems = [
        _("An image whose file is gone is left out: {url}", url=url)
        for url in bundle.get("missing_media", ())
    ]
    problems += [
        _(_TOO_MANY[key], count=count, limit=limit)
        for key, count, limit in over_import_limits(bundle)
    ]
    # An image takes four characters of the file for each three of its bytes.
    images = sum(4 * ((item.pop("size") + 2) // 3) for item in bundle["media"])
    if images + len(dumps_bundle(bundle).encode("utf-8")) > MAX_IMPORT_BYTES:
        cap = MAX_IMPORT_BYTES // (1024 * 1024)
        problems.append(_("The bundle is larger than the {cap} MB that an import takes.", cap=cap))
    return problems
