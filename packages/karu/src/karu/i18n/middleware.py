"""Middleware choosing the language of each request."""

from __future__ import annotations

from typing import Final

from karu._internal.scope import current_unit
from karu.i18n._translate import get_translations, preferred_locale, set_locale
from karu.i18n.catalog import Translations
from karu.middleware.base import Next
from karu.web._request_ext import UnreadOnShareable
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["LOCALE_SESSION_KEY", "SetLocale", "remember_locale"]

LOCALE_SESSION_KEY: Final = "locale"


def _saved_locale(request: Request, translations: Translations) -> str | None:
    """Return the language saved on the signed-in user, or else in the session."""
    session = request.session
    for raw in (
        preferred_locale(request.user()),
        session.get(LOCALE_SESSION_KEY) if session is not None else None,
    ):
        if isinstance(raw, str) and (found := translations.match(raw)) is not None:
            return found
    return None


class SetLocale:
    """Pick the language from the user, the session, or the ``Accept-Language`` header.

    Add it after the session and authentication middleware, so it can see both. When nothing
    matches a language the app has, the ``app.locale`` runtime setting (or ``AppConfig.locale``)
    applies.
    """

    async def handle(self, request: Request, next: Next) -> Response:
        translations = get_translations()
        unit = current_unit()
        if translations is None or unit is None:
            return await next(request)
        translations.refresh()
        # Both decide for every visitor: whoever has no saved language gets the browser's.
        unread = request.session is None and request.user() is None
        request.add_vary(UnreadOnShareable("Cookie") if unread else "Cookie")
        request.add_vary("Accept-Language")
        saved = _saved_locale(request, translations)
        if saved is not None:
            unit.locale = saved
        else:
            accept = request.headers.get("accept-language", "")
            negotiated = translations.negotiate(accept) if accept.strip() else None
            if negotiated is not None and accept.strip():
                unit.locale = negotiated
            else:
                runtime_default = None
                if request.app is not None:
                    raw_default = str(await request.app.settings.get("app.locale"))
                    runtime_default = translations.match(raw_default)
                unit.locale = runtime_default or translations.default
        return await next(request)


def remember_locale(request: Request, locale: str) -> None:
    """Switch to ``locale`` and keep it in the session for later requests.

    Raises ``ValueError`` when the app has no such language.
    """
    if request.session is None:
        raise RuntimeError("remember_locale() requires an active session on the request.")
    set_locale(locale)
    unit = current_unit()
    request.session.put(LOCALE_SESSION_KEY, unit.locale if unit is not None else locale)
