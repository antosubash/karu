"""The site header and footer: synced sections with fixed names, shown around every page."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from karu import db

from karu_pages.blocks import normalize_slug
from karu_pages.models import SyncedBlock

SITE_HEADER = "site-header"
SITE_FOOTER = "site-footer"
REGIONS = (SITE_HEADER, SITE_FOOTER)


def region_slugs(region: str, locale: str) -> tuple[str, str]:
    """Return the sections that can fill ``region`` on a page in ``locale``, best first."""
    return normalize_slug(f"{region}-{locale.replace('_', '-')}"), region


async def load_regions(locale: str) -> dict[str, list[dict[str, Any]]]:
    """Return the blocks of each region for a page in ``locale``."""
    wanted = [slug for region in REGIONS for slug in region_slugs(region, locale)]
    stmt = sa.select(SyncedBlock).where(SyncedBlock.slug.in_(wanted))
    async with db.session(read_only=True) as session:
        found = {item.slug: item.blocks or [] for item in (await session.scalars(stmt)).all()}
    return {
        region: next((found[slug] for slug in region_slugs(region, locale) if slug in found), [])
        for region in REGIONS
    }
