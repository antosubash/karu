"""Telling a studio page which of the drafts kept in the browser the server now has."""

from __future__ import annotations

from karu.web import Request

_SAVED = "content_saved_drafts"


def mark_saved(request: Request, draft: str) -> None:
    """Have the next studio page drop the browser's draft of ``draft``."""
    request.session.put(_SAVED, [*request.session.get(_SAVED, []), draft])


def take_saved(request: Request) -> list[str]:
    """Return the drafts to drop, once."""
    return list(request.session.pull(_SAVED, []))
