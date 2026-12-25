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
from karu.cookie import forever
from karu.session._encrypt import COOKIE_SEALER_KEY
from karu.web.asgi import mark_private

if TYPE_CHECKING:
    from karu._internal.scope import UnitScope
    from karu.cookie import Cookie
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
    used: bool = False
    returned: bool = False
    """Whether the handler's response is on its way out, so that it can no longer change."""


def visitor(request: Request) -> Visitor:
    """Return this browser's feature scope. Needs the ``IdentifyVisitor`` middleware.

    A response that asked for it is private, so that no shared cache hands one visitor's
    variant to another, error pages included.
    """
    unit = current_unit()
    state: _State | None = unit.get_extra(_STATE_KEY) if unit is not None else None
    if request.is_shareable:
        raise KaruError(
            "karu.feature.visitor() tells visitors apart, so it can't be used on a shareable() "
            "route."
        )
    if unit is None or state is None:
        raise KaruError(
            "karu.feature.visitor() needs the IdentifyVisitor() middleware on this route; "
            "add it after EncryptCookies."
        )
    if not state.used:
        # Later than this, a stream has sent its headers, or middleware further out has
        # already seen a response that looks shareable.
        if state.returned:
            raise KaruError(
                "Call karu.feature.visitor() in the handler, or in middleware placed after "
                "IdentifyVisitor(), before the response goes out."
            )
        state.used = True
        request.add_vary("Cookie")
        add_response_hook(unit, functools.partial(_finish, request, unit, state))
    return state.visitor


def _cookie(request: Request, state: _State) -> Cookie:
    """Build the cookie with the session cookie's reach, such as across subdomains."""
    config = getattr(getattr(request.app, "config", None), "session", None)
    same_site = str(getattr(config, "same_site", "lax")).lower()
    return forever(
        VISITOR_COOKIE,
        state.visitor.id,
        secure=bool(getattr(config, "secure", True)),
        domain=getattr(config, "domain", None),
        path=str(getattr(config, "path", "/")),
        samesite="strict" if same_site == "strict" else "none" if same_site == "none" else "lax",
    )


def _finish(request: Request, unit: UnitScope, state: _State, response: Response) -> Response:
    """Cover a response that didn't come from the middleware, such as an error page."""
    response = mark_private(response)
    if not state.is_new or any(c.name == VISITOR_COOKIE for c in response.cookies):
        return response
    cookie = _cookie(request, state)
    if (seal := unit.get_extra(COOKIE_SEALER_KEY)) is not None:
        cookie = seal(cookie)
    return response.with_cookie(cookie)


class IdentifyVisitor:
    """Give each browser an id in the ``karu_visitor`` cookie, for ``visitor(request)``.

    The cookie is only set once ``visitor()`` is called, so other pages stay cacheable. Add it
    after ``EncryptCookies``.
    """

    async def handle(self, request: Request, next: Next) -> Response:
        unit = current_unit()
        if unit is None:
            return await next(request)
        known = request.cookies.get(VISITOR_COOKIE, "")
        is_new = not _ID_RE.fullmatch(known)
        state = _State(Visitor(secrets.token_hex(16) if is_new else known), is_new)
        unit.set_extra(_STATE_KEY, state)
        sealed_outside = unit.get_extra(COOKIE_SEALER_KEY) is not None
        response = await next(request)
        if not sealed_outside and unit.get_extra(COOKIE_SEALER_KEY) is not None:
            raise KaruError("Put IdentifyVisitor() after EncryptCookies() in the middleware stack.")
        state.returned = True
        if not state.used:
            return response
        # Mark it here too, so that middleware around this one sees a private response.
        response = mark_private(response)
        return response.with_cookie(_cookie(request, state)) if state.is_new else response
