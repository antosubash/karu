"""A stable, anonymous feature scope for visitors who aren't signed in."""

from __future__ import annotations

import dataclasses
import functools
import re
import secrets
from typing import TYPE_CHECKING

from karu._internal.errors import KaruError
from karu._internal.response_hooks import add_response_hook
from karu._internal.scope import current_unit
from karu.cookie import encrypt, forever
from karu.session._encrypt import _DECRYPTED_COOKIES_KEY
from karu.web.asgi import mark_private

if TYPE_CHECKING:
    from karu.middleware.base import Next
    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["VISITOR_COOKIE", "IdentifyVisitor", "Visitor", "visitor"]

VISITOR_COOKIE = "karu_visitor"
_STATE_KEY = "karu.feature.visitor"
_ID_RE = re.compile(r"[0-9a-f]{32}")


@dataclasses.dataclass(frozen=True, slots=True)
class Visitor:
    """The feature scope of one browser."""

    id: str

    def feature_scope_id(self) -> str:
        return f"visitor:{self.id}"


@dataclasses.dataclass(slots=True)
class _State:
    visitor: Visitor
    is_new: bool
    encrypted: bool
    used: bool = False


def visitor(request: Request) -> Visitor:
    """Return this browser's feature scope. Needs the ``IdentifyVisitor`` middleware.

    A response that asked for it is private, so that no shared cache hands one visitor's
    variant to another, error pages included.
    """
    unit = current_unit()
    state: _State | None = unit.get_extra(_STATE_KEY) if unit is not None else None
    if unit is None or state is None:
        raise KaruError(
            "karu.feature.visitor() needs the IdentifyVisitor() middleware on this route; "
            "add it after EncryptCookies."
        )
    if not state.used:
        state.used = True
        request.add_vary("Cookie")
        add_response_hook(unit, functools.partial(_keep_visitor, request, state))
    return state.visitor


def _keep_visitor(request: Request, state: _State, response: Response) -> Response:
    """Mark the response private and give a new browser its cookie."""
    response = mark_private(response)
    if not state.is_new:
        return response
    config = getattr(getattr(request.app, "config", None), "session", None)
    cookie = forever(VISITOR_COOKIE, state.visitor.id, secure=bool(getattr(config, "secure", True)))
    # EncryptCookies has already run, or never saw this error response, so seal it here.
    if state.encrypted and (encrypter := request.app.encrypter) is not None:
        cookie = encrypt(cookie, encrypter)
    return response.with_cookie(cookie)


class IdentifyVisitor:
    """Give each browser an id in the ``karu_visitor`` cookie, for ``visitor(request)``.

    The cookie is only set once ``visitor()`` is called, so other pages stay cacheable. Add it
    after ``EncryptCookies``.
    """

    async def handle(self, request: Request, next: Next) -> Response:
        unit = current_unit()
        if unit is not None:
            known = request.cookies.get(VISITOR_COOKIE, "")
            is_new = not _ID_RE.fullmatch(known)
            state = _State(
                Visitor(secrets.token_hex(16) if is_new else known),
                is_new,
                encrypted=unit.get_extra(_DECRYPTED_COOKIES_KEY) is not None,
            )
            unit.set_extra(_STATE_KEY, state)
        return await next(request)
