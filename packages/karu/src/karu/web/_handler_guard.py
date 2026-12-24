"""Route-handler guard: catch a missing ``await`` (returned coroutine, un-awaited authorize)."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

from karu._internal.pending_auth import UnawaitedAuthorizationError, raise_if_unawaited
from karu._internal.scope import current_unit
from karu.web.response import Response

if TYPE_CHECKING:
    from karu.middleware.base import Next
    from karu.web.request import Request

__all__ = ["check_unawaited", "guard_handler"]


def check_unawaited(request: Request) -> None:
    """Fail closed if an ``authorize()`` created in this unit was never awaited."""
    try:
        raise_if_unawaited(current_unit())
    except UnawaitedAuthorizationError:
        request.set_reason(UnawaitedAuthorizationError.reason)
        raise


def guard_handler(handler: Any) -> Next:
    """Wrap a route handler so missing awaits raise inside the middleware chain.

    Raising here (rather than after the chain) lets transaction middleware roll back writes
    made by a handler whose ``authorize(...)`` was never awaited.
    """

    async def _guarded(request: Request) -> Response:
        result = await handler(request)
        if inspect.isawaitable(result):
            name = getattr(result, "__qualname__", type(result).__name__)
            close = getattr(result, "close", None)
            if callable(close):
                close()
            raise TypeError(
                f"Route handler for {request.method} {request.path} returned an un-awaited "
                f"{name!r} instead of a Response. Did you forget `await` "
                "(e.g. `return await disk_download(...)`)?"
            )
        check_unawaited(request)
        if not isinstance(result, Response):
            raise TypeError(
                f"Route handler for {request.method} {request.path} returned "
                f"{type(result).__name__} instead of a Response. Return one, such as "
                "`json_response(...)`, `html(...)` or `redirect(...)`."
            )
        return result

    return _guarded
