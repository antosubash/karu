"""Answer a ``shareable()`` route without looking at who the visitor is."""

from __future__ import annotations

from starlette.datastructures import Headers

from karu._internal.response_hooks import add_response_hook
from karu._internal.scope import USER_WAS_BOUND_EXTRA, require_unit
from karu.log.scrubber import is_secret_key
from karu.web.asgi import drop_cdn_headers, mark_private
from karu.web.errors import SECRET_HEADERS
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["hide_visitor"]


def _tells_who(name: str) -> bool:
    """Whether a header can name the visitor. ``Referer`` decides where ``back()`` leads."""
    return name in SECRET_HEADERS or name == "referer" or is_secret_key(name)


def hide_visitor(request: Request) -> None:
    """Take the visitor's cookies and credentials off ``request`` before the route's middleware.

    They stay off, so that a stream can't read them either. Whatever still finds out who the
    visitor is, such as a session started in the global middleware or a guard with a header of
    its own, makes the response private.
    """
    unit = require_unit("shareable()")

    inertia = request.is_inertia
    # Both ask for another answer at the same URL. The header stays, so that handlers, errors and
    # the session go on treating the request as they do anywhere else.
    unshared = inertia or "x-requested-with" in request.headers

    def decides_the_page(name: str) -> bool:
        # Without X-Inertia these still shape a full page, which a cache would then keep.
        return not inertia and name.startswith(("x-inertia", "precognition"))

    def finish(response: Response) -> Response:
        response = response.with_vary("Accept")  # wants_json() and prefers() read it
        if unshared:
            return drop_cdn_headers(response).with_header("Cache-Control", "no-store")
        if request.session is not None or unit.get_extra(USER_WAS_BOUND_EXTRA):
            return mark_private(response)
        return response

    raw = [
        (k, v)
        for k, v in request.headers.raw
        if not (_tells_who(name := k.decode("latin-1").lower()) or decides_the_page(name))
    ]
    request.make_shareable(Headers(raw=raw))
    add_response_hook(unit, finish)
