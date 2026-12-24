"""HTTP middleware gating routes on one or more active feature flags."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from karu.feature.types import normalize_feature_names

if TYPE_CHECKING:
    from karu.middleware.base import Next
    from karu.web.request import Request
    from karu.web.response import Response

__all__ = ["RequireFeature"]

type ScopeResolver = Callable[[Request], Any]
type InactiveHandler = (
    Callable[[Request, tuple[str, ...]], Awaitable[Response] | Response]
    | Callable[[Request], Awaitable[Response] | Response]
)


def _accepts_two_positional(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
    return positional >= 2


class RequireFeature:
    """Middleware allowing a request through only when all named features are active.

    Resolves the feature scope via ``scope(request)`` when provided, or defaults to
    ``request.user()`` (which evaluates to ``None`` / global scope for guests).
    Returns HTTP ``status`` (default ``404``) or delegates to ``on_inactive`` when any
    required feature is inactive.
    """

    def __init__(
        self,
        *features: str,
        scope: ScopeResolver | None = None,
        status: int = 404,
        on_inactive: InactiveHandler | None = None,
    ) -> None:
        normalized = normalize_feature_names(features, caller="RequireFeature")
        if not normalized:
            raise ValueError("RequireFeature requires at least one feature name.")
        if isinstance(status, bool) or not isinstance(status, int) or status < 100 or status > 599:
            raise ValueError(
                f"RequireFeature status must be a valid HTTP status code (got {status!r})."
            )
        if scope is not None and not callable(scope):
            raise TypeError(f"RequireFeature scope must be callable, got {type(scope).__name__}.")
        if on_inactive is not None and not callable(on_inactive):
            raise TypeError(
                f"RequireFeature on_inactive must be callable, got {type(on_inactive).__name__}."
            )
        self._features: tuple[str, ...] = tuple(normalized)
        self._scope: ScopeResolver | None = scope
        self._status: int = status
        self._on_inactive: InactiveHandler | None = on_inactive

    @property
    def features(self) -> tuple[str, ...]:
        return self._features

    async def _resolve_scope(self, request: Request) -> Any:
        if self._scope is None:
            return request.user()
        resolved = self._scope(request)
        if inspect.isawaitable(resolved):
            return await resolved
        return resolved

    async def _inactive_response(self, request: Request) -> Response:
        request.set_reason("feature-inactive")
        if self._on_inactive is not None:
            handler: Any = self._on_inactive
            res = (
                handler(request, self._features)
                if _accepts_two_positional(handler)
                else handler(request)
            )
            return await res if inspect.isawaitable(res) else res
        from karu.web.response import json_response

        try:
            message = HTTPStatus(self._status).phrase
        except ValueError:
            message = "Feature Not Available"
        return json_response({"message": message}, status=self._status)

    async def handle(self, request: Request, next: Next) -> Response:
        scope_val = await self._resolve_scope(request)
        if await request.app.features.all_active(self._features, scope=scope_val):
            return await next(request)
        return await self._inactive_response(request)

    async def __call__(self, request: Request, next: Next) -> Response:
        return await self.handle(request, next)
