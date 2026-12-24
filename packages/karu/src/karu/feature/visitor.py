"""A stable, anonymous feature scope for visitors who aren't signed in."""

from __future__ import annotations

import dataclasses
import re
import secrets
from typing import TYPE_CHECKING

from karu._internal.errors import HttpError, KaruError
from karu._internal.scope import current_unit
from karu.cookie import forever
from karu.web.errors import handle_error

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
    used: bool = False


def visitor(request: Request) -> Visitor:
    """Return this browser's feature scope. Needs the ``IdentifyVisitor`` middleware.

    A response that asked for it is private, so that no shared cache hands one visitor's
    variant to another.
    """
    unit = current_unit()
    state: _State | None = unit.get_extra(_STATE_KEY) if unit is not None else None
    if state is None:
        raise KaruError(
            "karu.feature.visitor() needs the IdentifyVisitor() middleware on this route; "
            "add it after EncryptCookies."
        )
    state.used = True
    return state.visitor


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
        try:
            resp = await next(request)
        except HttpError as exc:
            if not state.used:
                raise
            # Answer here, so that a new visitor keeps the id and the error page stays private.
            app = request.app
            debug = bool(
                getattr(getattr(getattr(app, "config", None), "app", None), "debug", False)
            )
            errors = getattr(app, "_errors", None)
            resp = await handle_error(request, exc, debug=debug, errors_cfg=errors)
        if not state.used:
            return resp
        from karu.web.asgi import mark_private

        request.add_vary("Cookie")
        resp = mark_private(resp)
        if state.is_new:
            config = getattr(getattr(request.app, "config", None), "session", None)
            resp = resp.with_cookie(
                forever(
                    VISITOR_COOKIE,
                    state.visitor.id,
                    secure=bool(getattr(config, "secure", True)),
                )
            )
        return resp
