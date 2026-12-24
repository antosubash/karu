"""Middleware choosing the language of each request."""

from __future__ import annotations

from typing import Final

from karu._internal.scope import current_unit
from karu.i18n._translate import get_translations, preferred_locale, set_locale
from karu.i18n.catalog import Translations
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["LOCALE_SESSION_KEY", "SetLocale", "remember_locale"]

LOCALE_SESSION_KEY: Final = "locale"


def _saved_locale(r: Request, translations: Translations) -> str | None:
    """Return the language saved on the signed-in user, or else in the session."""
    session = r.session
    for raw in (
        preferred_locale(r.user()),
        session.get(LOCALE_SESSION_KEY) if session is not None else None,
    ):
        if isinstance(raw, str) and (found := translations.match(raw)) is not None:
            return found
    return None


class SetLocale:
    """Pick the language from the user, the session, or the ``Accept-Language`` header.

    Add it after the session and authentication middleware, so it can see both. When nothing
    matches a language the app has, ``APP_LOCALE`` applies.
    """

    async def handle(self, r: Request, next: Next) -> Response:
        translations = get_translations()
        unit = current_unit()
        if translations is None or unit is None:
            return await next(r)
        translations.refresh()
        saved = _saved_locale(r, translations)
        if saved is not None:
            unit.locale = saved
            return await next(r)
        unit.locale = translations.negotiate(r.headers.get("accept-language", ""))
        # The kernel adds the Vary header, which error responses need as well.
        unit.locale_negotiated = True
        return await next(r)


def remember_locale(r: Request, locale: str) -> None:
    """Switch to ``locale`` and keep it in the session for later requests.

    Raises ``ValueError`` when the app has no such language.
    """
    if r.session is None:
        raise RuntimeError("remember_locale() requires an active session on the request.")
    set_locale(locale)
    unit = current_unit()
    r.session.put(LOCALE_SESSION_KEY, unit.locale if unit is not None else locale)
