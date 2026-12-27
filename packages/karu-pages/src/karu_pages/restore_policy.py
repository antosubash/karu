"""What restoring a snapshot does to a page, and how that is said before it is done.

A restore never takes a live page offline, and never publishes what visitors may not have seen.
"""

from __future__ import annotations

from karu.i18n import gettext as _
from karu.i18n import ngettext

from karu_pages.models import Page, PageSnapshot


def has_live_copy(status: str, published_title: str | None) -> bool:
    """Return whether a snapshot says what visitors saw when it was taken.

    Drafts have nothing to say. Published snapshots made before the published copy was kept hold
    one copy, usually the draft.
    """
    return status == "published" and published_title is not None


def keeps_live_version(snapshot: PageSnapshot, page: Page | None) -> bool:
    """Return whether restoring leaves what visitors see of ``page`` as it is."""
    return (
        page is not None
        and page.is_published
        and not has_live_copy(snapshot.status, snapshot.published_title)
    )


def restored_address(snapshot: PageSnapshot, page: Page | None) -> tuple[str, str]:
    """Return the ``(locale, slug)`` the page has after the restore."""
    if page is not None and keeps_live_version(snapshot, page):
        return page.locale, page.slug
    return snapshot.locale, snapshot.slug


def restore_confirmation(status: str, published_title: str | None) -> str:
    """Return the question asked before one snapshot is restored."""
    if has_live_copy(status, published_title):
        return _(
            "Restore this snapshot? Visitors see its published version at once. "
            "The page is saved as it is now first."
        )
    if status == "published":
        return _(
            "Restore this snapshot? It was made before an upgrade and may hold edits that were "
            "never published, so nothing new goes online: a live page gets them as unpublished "
            "changes, any other page as a draft. The page is saved as it is now first."
        )
    return _(
        "Restore this snapshot? It was taken while the page was a draft. A live page stays "
        "online as it is and gets this as unpublished changes. The page is saved as it is now "
        "first."
    )


def batch_confirmation(count: int) -> str:
    """Return the question asked before the snapshots of ``count`` pages are restored at once."""
    return (
        ngettext(
            "Restore {n} page from this set?",
            "Restore all {n} pages from this set?",
            count,
        )
        + " "
        + _(
            "Live pages stay online. Copies taken of drafts, or made before an upgrade, don't go "
            "online by themselves. Every page is saved as it is now first."
        )
    )
