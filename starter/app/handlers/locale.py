"""Handler behind the language switcher."""

from __future__ import annotations

from contextlib import suppress

from karu import inertia
from karu.i18n import remember_locale
from karu.web import Request, Response, back


async def update(request: Request) -> Response:
    """Remember the chosen language, then reload the whole page in it."""
    with suppress(ValueError):  # Anything else keeps the current language.
        remember_locale(request, str(await request.input("locale", "")))
    return inertia.location(back(request).headers["location"], request=request)
