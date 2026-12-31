"""Automatic and manual loop-safe redirect tracking for page slugs."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from karu_pages.models import PageRedirect

_MAX_CHAIN_HOPS = 16


async def record_slug_redirect(
    session: AsyncSession,
    *,
    locale: str,
    old_slug: str,
    new_slug: str,
    status_code: int = 301,
) -> None:
    """Record ``old_slug -> new_slug`` when a published page is renamed (loop- and chain-safe)."""
    if not old_slug or not new_slug or old_slug == new_slug:
        return

    # 1. Remove any redirect whose source is the newly claimed target (breaks A->B->A loops).
    await session.execute(
        sa.delete(PageRedirect).where(
            PageRedirect.locale == locale,
            PageRedirect.from_slug == new_slug,
        )
    )

    # 2. Point existing redirects targeting old_slug directly to new_slug (flattens A->B->C).
    await session.execute(
        sa.update(PageRedirect)
        .where(
            PageRedirect.locale == locale,
            PageRedirect.to_slug == old_slug,
        )
        .values(to_slug=new_slug)
    )

    # 3. Upsert the direct old_slug -> new_slug redirect.
    await _upsert_redirect(
        session,
        locale=locale,
        from_slug=old_slug,
        to_slug=new_slug,
        status_code=status_code,
    )


async def record_manual_redirect(
    session: AsyncSession,
    *,
    locale: str,
    from_slug: str,
    to_slug: str,
    status_code: int = 301,
) -> str:
    """Record a manual ``from_slug -> to_slug`` redirect without deleting target rules.

    Follows any existing redirect chain starting at ``to_slug`` so ``A -> B`` when ``B -> C``
    exists flattens cleanly to ``A -> C`` while preserving ``B -> C``. Raises ``ValueError``
    if the redirect would form a cycle. Returns the slug the redirect now leads to.
    """
    if not from_slug or not to_slug or from_slug == to_slug:
        raise ValueError("Source and target slugs must be distinct.")

    final_target = await redirect_target(
        session, locale=locale, from_slug=from_slug, to_slug=to_slug
    )

    # Flatten any existing redirects pointing to from_slug so they target final_target directly.
    await session.execute(
        sa.update(PageRedirect)
        .where(
            PageRedirect.locale == locale,
            PageRedirect.to_slug == from_slug,
        )
        .values(to_slug=final_target)
    )
    await _upsert_redirect(
        session,
        locale=locale,
        from_slug=from_slug,
        to_slug=final_target,
        status_code=status_code,
    )
    return final_target


async def clear_redirect_for_slug(
    session: AsyncSession,
    *,
    locale: str,
    slug: str,
) -> None:
    """Delete any redirect originating at ``(locale, slug)`` when a page claims that slug."""
    if not slug:
        return
    await session.execute(
        sa.delete(PageRedirect).where(
            PageRedirect.locale == locale,
            PageRedirect.from_slug == slug,
        )
    )


async def clear_redirects_for_slugs(
    session: AsyncSession,
    targets: list[tuple[str, str]],
) -> None:
    """Delete redirects originating at any ``(locale, slug)`` pair in batched queries."""
    from itertools import batched

    pairs = sorted({(locale, slug) for locale, slug in targets if slug})
    if not pairs:
        return
    if len(pairs) == 1:
        locale, slug = pairs[0]
        await clear_redirect_for_slug(session, locale=locale, slug=slug)
        return
    by_locale: dict[str, list[str]] = {}
    for locale, slug in pairs:
        by_locale.setdefault(locale, []).append(slug)
    for locale, slugs in by_locale.items():
        for chunk in batched(slugs, 500):
            await session.execute(
                sa.delete(PageRedirect).where(
                    PageRedirect.locale == locale,
                    PageRedirect.from_slug.in_(chunk),
                )
            )


async def redirect_target(
    session: AsyncSession, *, locale: str, from_slug: str, to_slug: str
) -> str:
    """Return where a redirect from ``from_slug`` to ``to_slug`` ends, past further redirects.

    Raises ``ValueError`` if it would lead round in a circle.
    """
    final_target = to_slug
    seen = {from_slug, to_slug}
    for _ in range(_MAX_CHAIN_HOPS):
        nxt = await redirect_from(session, locale=locale, from_slug=final_target)
        if nxt is None:
            break
        if nxt.to_slug in seen:
            raise ValueError("Redirect would create a loop.")
        seen.add(nxt.to_slug)
        final_target = nxt.to_slug
    return final_target


async def redirect_from(
    session: AsyncSession, *, locale: str, from_slug: str
) -> PageRedirect | None:
    """Return the redirect that starts at ``(locale, from_slug)``."""
    stmt = sa.select(PageRedirect).where(
        PageRedirect.locale == locale, PageRedirect.from_slug == from_slug
    )
    return (await session.scalars(stmt)).first()


async def _upsert_redirect(
    session: AsyncSession,
    *,
    locale: str,
    from_slug: str,
    to_slug: str,
    status_code: int,
) -> None:
    existing = await redirect_from(session, locale=locale, from_slug=from_slug)
    if existing is not None:
        existing.to_slug = to_slug
        existing.status_code = status_code
    else:
        session.add(
            PageRedirect(
                locale=locale,
                from_slug=from_slug,
                to_slug=to_slug,
                status_code=status_code,
            )
        )
