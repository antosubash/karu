"""Whether the studio can offer the pictures of the page builder's media library."""

from __future__ import annotations

from karu import services_of
from karu.auth import allows
from karu_pages.settings import Settings as PagesSettings


async def media_context() -> dict[str, bool]:
    """Return what the editor screens need to know about the media library.

    Without a public path, a picture's address needs a sign-in, so readers couldn't see it. An
    app's own ``PagesPackage`` may also let other people in than the content studio does.
    """
    settings = services_of(PagesSettings)
    return {"media_library": settings.public_path is not None and await allows(settings.can_edit)}
