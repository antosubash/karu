"""Whose the forms are that a browser keeps: an opaque mark of the signed-in user.

The browser stores each form with the mark its page had, and only sends it while the server says
that the same user is signed in. The mark names nobody and proves nothing, so it is no secret, but
it depends on the visitor: a response that has one is ``private``.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any, Final

from karu import dates
from karu._internal.signing import sign_message
from karu.cookie import Cookie

if TYPE_CHECKING:
    from karu.app import App
    from karu.web.request import Request

__all__ = [
    "KEEP_FORMS_FOR",
    "LEFT_COOKIE",
    "logout_cookies",
    "owner_marks",
    "server_time",
    "session_print",
    "signed_in_key",
]

KEEP_FORMS_FOR: Final = 7 * 86400  # the same as MAX_AGE in sw-queue.js
LEFT_COOKIE: Final = "karu-pwa-left-"
_DOMAIN: Final = "pwa-owner"


def signed_in_key(request: Request) -> str | None:
    """Name who is signed in to the session, ``""`` for a guest, ``None`` if it can't be told.

    A visitor with a remember cookie that no guard has looked at may be a user, so they are no
    guest: the session's own address would sign them in.

    Only a session login counts. The browser asks for the mark at an address of its own, where a
    user who was bound in another way, such as by a ``via()`` guard of one route, isn't known.
    """
    from karu.auth.guard import SessionGuard
    from karu.auth.via import user
    from karu.reverb.access import current_user_key

    session = request.session
    if session is None or request.is_shareable:
        return None
    if (key := SessionGuard._session_user_key(request)) is not None:
        return key
    if session.user_id is not None:  # TestClient.acting_as()
        return current_user_key()
    app = request.app
    if app.users is not None and app.session_guard.may_be_remembered(request):
        return None
    return "" if user() is None else None


def owner_marks(app: App, key: str) -> tuple[str, ...]:
    """The mark of the user that ``key`` names, and those made with ``APP_PREVIOUS_KEYS``.

    A guest's is ``""``.
    """
    if not key or app.encrypter is None:
        return ("",)
    keys = app.encrypter.sign_keys(domain=_DOMAIN)
    return tuple(sign_message((secret,), key.encode())[:32] for secret in keys)


def session_print(session: Any) -> str:
    """Name a login's CSRF token, which each login and logout replaces.

    A page compares it with the readable ``XSRF-TOKEN`` cookie, to see that nobody has signed in
    or out since the page was made.
    """
    return hashlib.sha256(session.token().encode()).hexdigest()[:16]


def server_time() -> int:
    """Now, in milliseconds. The scripts compare such times, and never the device's own clock."""
    return int(dates.now().timestamp() * 1000)


def logout_cookies(app: App, key: str) -> list[Cookie]:
    """Cookies that tell the scripts of the browser whose forms to delete.

    The value is the time, for pages of the user that are still open in another tab. An expired
    session sets none, so its forms stay. The scripts delete the cookies again. Each
    user has a cookie of their own, so that a second logout doesn't replace the first one's.
    """
    secure = bool(app.config.session.secure)
    return [
        Cookie(
            LEFT_COOKIE + mark,
            str(server_time()),
            max_age=KEEP_FORMS_FOR,
            secure=secure,
            httponly=False,
        )
        for mark in owner_marks(app, key)
        if mark
    ]
