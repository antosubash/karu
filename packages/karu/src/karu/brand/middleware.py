"""Per-request theme mode preference middleware and cookie helper."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from karu._internal.scope import current_app, current_unit
from karu.brand.models import Brand
from karu.cookie import Cookie, forever, forget

if TYPE_CHECKING:
    from karu.middleware.base import Next
    from karu.web.request import Request
    from karu.web.response import Response

type ThemeMode = Literal["light", "dark", "system"]

__all__ = [
    "THEME_COOKIE_NAME",
    "ThemeMode",
    "ThemePreference",
    "current_brand",
    "set_theme_mode",
    "theme_cookie",
    "theme_mode",
]

THEME_COOKIE_NAME: Final = "karu_theme"
_THEME_MODE_EXTRA: Final = "karu.theme_mode"
_VALID_MODES: Final[frozenset[str]] = frozenset({"light", "dark", "system"})
_EXPLICIT_MODES: Final[frozenset[str]] = frozenset({"light", "dark"})


def current_brand() -> Brand:
    """Return the active application's resolved ``Brand``, or default ``Brand()``."""
    app = current_app()
    if app is None:
        return Brand()
    return app.brand


def theme_mode() -> str:
    """Return ``'light'``, ``'dark'``, or ``''`` (follow system) for the active request."""
    unit = current_unit()
    if unit is None:
        return ""
    mode = unit.get_extra(_THEME_MODE_EXTRA, "")
    return mode if mode in _EXPLICIT_MODES else ""


def set_theme_mode(mode: str) -> None:
    """Set the active request's theme mode to ``'light'``, ``'dark'``, or ``'system'``."""
    if mode not in _VALID_MODES:
        raise ValueError(f"Unsupported theme mode {mode!r}. Use 'light', 'dark', or 'system'.")
    unit = current_unit()
    if unit is not None:
        unit.set_extra(_THEME_MODE_EXTRA, "" if mode == "system" else mode)


def theme_cookie(
    mode: str,
    *,
    name: str = THEME_COOKIE_NAME,
    secure: bool = True,
) -> Cookie:
    """Build a cookie persisting ``mode`` (or clearing it when ``mode == 'system'``).

    When ``EncryptCookies`` is on the web stack, either keep ``name`` encrypted (server-driven
    POST toggle) or exclude ``name`` via ``EncryptCookies(except_=(THEME_COOKIE_NAME,))`` if
    client scripts should also read or write it directly.
    """
    if mode not in _VALID_MODES:
        raise ValueError(f"Unsupported theme mode {mode!r}. Use 'light', 'dark', or 'system'.")
    if mode == "system":
        return forget(name, secure=secure)
    return forever(name, mode, secure=secure, httponly=False, samesite="lax")


class ThemePreference:
    """Read a visitor's light/dark preference cookie into the current request scope.

    Enables server-rendered ``<html data-theme="...">`` with zero flash of wrong theme and
    zero inline scripts. Add after ``EncryptCookies()`` unless ``cookie_name`` is excluded.
    """

    __slots__ = ("cookie_name",)

    def __init__(self, *, cookie_name: str = THEME_COOKIE_NAME) -> None:
        self.cookie_name = cookie_name

    async def handle(self, request: Request, next: Next) -> Response:
        from karu.web._request_ext import UnreadOnShareable

        unit = current_unit()
        if unit is None:
            return await next(request)
        raw = request.cookies.get(self.cookie_name)
        if isinstance(raw, str) and raw in _EXPLICIT_MODES:
            request.add_vary("Cookie")
            unit.set_extra(_THEME_MODE_EXTRA, raw)
        else:
            request.add_vary(UnreadOnShareable("Cookie"))
            unit.set_extra(_THEME_MODE_EXTRA, "")
        return await next(request)
