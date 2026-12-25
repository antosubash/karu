"""What a route's middleware tells OpenAPI about the route."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "BEARER_SCHEME",
    "SESSION_SCHEME",
    "RouteMiddlewareHints",
    "inspect_route_middleware",
    "resolve_route_middleware",
]


@dataclass(frozen=True, slots=True)
class RouteMiddlewareHints:
    """OpenAPI security and error-response hints derived from route middleware."""

    auth_schemes: tuple[str, ...] = ()
    """Alternatives: a request needs one of them."""
    throttled: bool = False
    verified_email: bool = False
    token_scopes: tuple[str, ...] = ()
    """What an API token must be allowed to do."""
    precognitive: bool = False


BEARER_SCHEME = "bearerAuth"
SESSION_SCHEME = "sessionAuth"


def resolve_route_middleware(app: Any, route: Any) -> tuple[Any, ...]:
    """Resolve the full middleware tuple (global + stack - without + route) for a route."""
    stacks = app._middleware
    stack_items = stacks.for_name(route.stack).without(route.without_middleware)
    return (*stacks.global_.items(), *stack_items, *route.middleware)


def _uses_session(authenticate: Any) -> bool:
    from karu.auth.guard import SessionGuard

    guard = getattr(authenticate, "_guard", None)  # None stands for the app's session guard
    return guard is None or isinstance(guard, SessionGuard)


def inspect_route_middleware(app: Any, route: Any) -> RouteMiddlewareHints:
    """Derive OpenAPI security and error-response hints from a route's resolved middleware."""
    from karu.auth.middleware import Authenticate, RequireVerifiedEmail
    from karu.auth.token_scopes import RequireTokenScopes
    from karu.auth.via import ViaGuard
    from karu.rate.middleware import Throttle
    from karu.validation.precognition import HandlePrecognition

    accepted: list[str] = []
    requires_auth = False
    throttled = False
    verified_email = False
    token_scopes: list[str] = []
    precognitive = route.precognitive

    for mw in resolve_route_middleware(app, route):
        if mw is Authenticate or isinstance(mw, Authenticate):
            if not requires_auth:  # else it accepts the user that via() has signed in
                accepted.append(SESSION_SCHEME if _uses_session(mw) else BEARER_SCHEME)
            requires_auth = True
        elif isinstance(mw, ViaGuard):
            accepted.append(BEARER_SCHEME)
            if mw.accepts_session:
                accepted.append(SESSION_SCHEME)
            requires_auth = requires_auth or not getattr(mw, "_optional", False)
        if isinstance(mw, RequireVerifiedEmail) or mw is RequireVerifiedEmail:
            verified_email = True
        if isinstance(mw, RequireTokenScopes):
            token_scopes.extend(mw.scopes)
            requires_auth = True
        if isinstance(mw, Throttle) or mw is Throttle:
            throttled = True
        if isinstance(mw, HandlePrecognition) or mw is HandlePrecognition:
            precognitive = True

    return RouteMiddlewareHints(
        auth_schemes=tuple(dict.fromkeys(accepted)) if requires_auth else (),
        throttled=throttled,
        verified_email=verified_email,
        token_scopes=tuple(dict.fromkeys(token_scopes)),
        precognitive=precognitive,
    )
