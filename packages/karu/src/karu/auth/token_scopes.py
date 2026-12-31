"""Who an API token is, and what its scopes let a request do. Loads without a database driver."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from karu._internal.errors import ForbiddenError, UnauthorizedError
from karu._internal.scope import current_unit
from karu.auth.via import AUTH_TOKEN_SCOPE_KEY, bearer_challenge, check, user
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "ApiToken",
    "RequireTokenScopes",
    "api_token",
    "checked_scopes",
    "current_token",
    "token_allows",
]

_ALL_SCOPES = "*"
# RFC 6749. Without spaces and quotes, a list of scopes fits in one column and one header.
_SCOPE = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")


def checked_scopes(scopes: Iterable[str]) -> tuple[str, ...]:
    """Return the scopes without repeats, or raise if one can't be stored or sent in a header."""
    if isinstance(scopes, str):
        raise TypeError(f"Pass the scopes as a list: [{scopes!r}].")
    found = tuple(dict.fromkeys(scopes))
    if not found:
        raise ValueError(f"Name at least one scope, or {_ALL_SCOPES!r} for all of them.")
    for scope in found:
        if not isinstance(scope, str) or not _SCOPE.fullmatch(scope):
            raise ValueError(f"{scope!r} is not a scope: use text without spaces and quotes.")
    return found


@dataclass(frozen=True, slots=True)
class ApiToken:
    """A stored token, without its secret. A token of no user is itself the signed-in user."""

    id: str
    name: str
    scopes: tuple[str, ...]
    user_id: Any = None
    created_at: datetime | None = None
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    """Kept to the minute."""

    def auth_id(self) -> str:
        """Return an id that no user has, for ``auth.id()`` and what is stored by it."""
        return f"token:{self.id}"

    def allows(self, *scopes: str) -> bool:
        """Return whether the token has every one of ``scopes``."""
        return _ALL_SCOPES in self.scopes or set(scopes) <= set(self.scopes)


async def api_token(request: Request) -> Any | None:
    """Sign in with an API token of the app: ``router.middleware(via(api_token))``."""
    return await request.app.api_tokens.authenticate(request)


def current_token() -> ApiToken | None:
    """Return the API token that signed the active request in, if one did.

    Its scopes go on counting when the app binds another user during the request.
    """
    signed_in = user()
    if signed_in is None or isinstance(signed_in, ApiToken):
        return signed_in
    unit = current_unit()
    token: ApiToken | None = None if unit is None else unit.get_extra(AUTH_TOKEN_SCOPE_KEY)
    return token


def token_allows(*scopes: str) -> bool:
    """Return whether the request may do what needs ``scopes``.

    Scopes limit a token, not a person: a user who signed in without one, such as with a session,
    has them all. A guest has none.
    """
    token = current_token()
    return check() if token is None else token.allows(*scopes)


class RequireTokenScopes:
    """Refuse API tokens that lack one of the scopes. Put it after ``via(api_token)``."""

    def __init__(self, *scopes: str) -> None:
        self.scopes = checked_scopes(scopes)

    async def handle(self, request: Request, next: Next) -> Response:
        needed = " ".join(self.scopes)
        if not check():
            base = bearer_challenge(request)
            sep = " " if base == "Bearer" else ", "
            raise UnauthorizedError(headers={"WWW-Authenticate": f'{base}{sep}scope="{needed}"'})
        if not token_allows(*self.scopes):
            raise ForbiddenError(
                "This token lacks a scope it needs: {scopes}.",
                values={"scopes": needed},
                reason="insufficient-scope",
                headers={
                    "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{needed}"'
                },
            )
        return await next(request)
