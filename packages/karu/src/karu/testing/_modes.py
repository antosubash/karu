"""TestClient request modes: ``acting_as``, ``without_csrf``, ``as_browser``; travel coercion."""

from __future__ import annotations

from collections.abc import Callable, Iterable, MutableMapping
from datetime import datetime, timedelta
from typing import Any, NoReturn, Self

from karu._internal.clock import FrozenClock
from karu.auth.contracts import user_type_name
from karu.auth.token_scopes import ApiToken, checked_scopes
from karu.auth.via import ACT_AS_TOKEN_SCOPE_KEY, ACT_AS_USER_SCOPE_KEY
from karu.session._csrf import CSRF_SKIP_SCOPE_KEY
from karu.session.session import (
    SESSION_ACT_AS_SCOPE_KEY,
    SESSION_ACT_AS_TYPE_SCOPE_KEY,
    SESSION_PASSWORD_CONFIRMED_SCOPE_KEY,
)
from karu.web.input import is_json_media_type

__all__ = ["ClientModes", "Restore", "coerce_travel"]


class Restore:
    """Applied-immediately client setting; also a context manager that restores on exit.

    Everything else is the client's, so ``await client.without_csrf().post(...)`` works. The
    setting stays on for later requests until it is restored.
    """

    def __init__(self, client: Any, restore: Callable[[], None]) -> None:
        self._client = client
        self._restore = restore

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") and name != "_require_fakes_entered":  # seed_once(handle)
            raise AttributeError(name)
        return getattr(self._client, name)

    def acting_as(self, user: Any | None, *, scopes: Iterable[str] | None = None) -> NoReturn:
        self._refuse_chain()

    def without_csrf(self) -> NoReturn:
        self._refuse_chain()

    def as_browser(self) -> NoReturn:
        self._refuse_chain()

    def password_confirmed(self) -> NoReturn:
        self._refuse_chain()

    def _refuse_chain(self) -> NoReturn:
        # Which of the settings ``with`` would undo is anyone's guess.
        raise TypeError(
            "Set request modes on the client, not on the handle of another mode: "
            "`with client.without_csrf(), client.acting_as(user):`."
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._restore()


def coerce_travel(value: Any) -> timedelta | datetime:
    """Accept timedelta/datetime or a number of seconds; raise TypeError for anything else."""
    if isinstance(value, (timedelta, datetime)):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return timedelta(seconds=value)
    raise TypeError(
        "travel() expects a timedelta, a datetime, or a number of seconds, "
        f"got {type(value).__name__}."
    )


def _auth_id(user: Any) -> int | str:
    if isinstance(user, (int, str)) and not isinstance(user, bool):
        return user
    auth_id = getattr(user, "auth_id", None)
    found = auth_id() if callable(auth_id) else getattr(user, "id", None)
    if isinstance(found, (int, str)) and not isinstance(found, bool):
        return found
    raise TypeError(
        "acting_as() expects a user with an auth_id() method or an int/str `id`, "
        f"a raw user id, or None; got {type(user).__name__}."
    )


def _accept_pages(scope: MutableMapping[str, Any]) -> None:
    """Replace the HTTP client's default ``Accept: */*``, unless the body is JSON."""
    headers = list(scope.get("headers", ()))
    content_type = next((value for name, value in headers if name == b"content-type"), b"")
    if not is_json_media_type(content_type.decode("latin-1").partition(";")[0].strip().lower()):
        scope["headers"] = [
            (name, b"text/html" if (name, value) == (b"accept", b"*/*") else value)
            for name, value in headers
        ]


class ClientModes:
    """Mixin giving ``TestClient`` per-request ASGI scope flags (testing-only, never server-set)."""

    _acting_as_id: int | str | None = None
    _acting_as_type: str | None = None
    _acting_as_user: Any = None
    _token: ApiToken | None = None
    _csrf_disabled: bool = False
    _browser: bool = False
    _password_confirmed: bool = False
    _clock: FrozenClock

    def travel(self, delta_or_dt: timedelta | datetime | float) -> datetime:
        """Advance the frozen clock by a timedelta, to a datetime, or by N seconds."""
        return self._clock.travel(coerce_travel(delta_or_dt))

    def freeze_time(self, dt: datetime | None = None) -> datetime:
        return self._clock.freeze(dt)

    def acting_as(self, user: Any | None, *, scopes: Iterable[str] | None = None) -> Restore:
        """Authenticate following requests as ``user`` through the app's session/guard.

        The session middleware seeds ``session.user_id`` for every request, so the app's real
        guard (``Authenticate(guard)``, ``SessionGuard.authenticate_request``) resolves the user
        with no login round trip. Applies immediately (until ``acting_as(None)``) and works as a
        context manager restoring the previous identity. Accepts a user, any object with an
        ``id``, a raw user id, or ``None`` to clear. A raw id passes any session guard; a user
        object only passes session guards for its own type. A session guard needs
        ``StartSession`` in the route's middleware stack.

        A ``via()`` guard, such as a token guard, takes the user object itself when no resolver
        finds one. It can't tell the type, so pass what the resolver returns; a raw id can't log
        in to it.

        ``scopes`` signs in with an API token of ``user`` that has only those scopes, instead of
        with a session. For a token of no user, pass an ``ApiToken`` as the user.
        """
        user_id = None if user is None else _auth_id(user)
        is_object = not isinstance(user, int | str | None)
        token = user if isinstance(user, ApiToken) else None
        if scopes is not None:
            if token is not None or not is_object:
                raise TypeError("acting_as(user, scopes=...) needs the user object of the token.")
            token = ApiToken("acting_as", "acting_as", checked_scopes(scopes), user_id=user_id)
        previous = self._acting_as_id, self._acting_as_type, self._acting_as_user, self._token
        self._acting_as_id = user_id
        self._token = token
        self._acting_as_type = user_type_name(user) if is_object else None
        self._acting_as_user = user if is_object else None

        def _restore() -> None:
            (
                self._acting_as_id,
                self._acting_as_type,
                self._acting_as_user,
                self._token,
            ) = previous

        return Restore(self, _restore)

    def without_csrf(self) -> Restore:
        """Skip ``ValidateCSRFToken`` for following requests (context manager restores).

        CSRF stays enforced by default so security tests remain honest.
        """
        previous = self._csrf_disabled
        self._csrf_disabled = True

        def _restore() -> None:
            self._csrf_disabled = previous

        return Restore(self, _restore)

    def as_browser(self) -> Restore:
        """Ask for pages in following requests, as a browser does (context manager restores).

        Without it a request accepts anything, and gets the answers of an API: ``401`` instead of
        a redirect to the login page, ``422`` instead of the form with its errors. Requests with a
        JSON body or an ``Accept`` header of their own stay as they are.
        """
        previous = self._browser
        self._browser = True

        def _restore() -> None:
            self._browser = previous

        return Restore(self, _restore)

    def password_confirmed(self) -> Restore:
        """Mark the user's password as recently confirmed for following requests."""
        previous = self._password_confirmed
        self._password_confirmed = True

        def _restore() -> None:
            self._password_confirmed = previous

        return Restore(self, _restore)

    def _acting_as_hint(self, status: int) -> str | None:
        if status == 401 and self._acting_as_id is not None and self._acting_as_user is None:
            return (
                "if a via() guard protects this route, pass acting_as() the user object, not its id"
            )
        return None

    def _apply_request_modes(self, scope: MutableMapping[str, Any]) -> None:
        if self._acting_as_id is not None:
            if self._token is None:
                scope[SESSION_ACT_AS_SCOPE_KEY] = self._acting_as_id
                scope[SESSION_ACT_AS_TYPE_SCOPE_KEY] = self._acting_as_type
            else:
                scope[ACT_AS_TOKEN_SCOPE_KEY] = self._token
            if self._acting_as_user is not None:
                scope[ACT_AS_USER_SCOPE_KEY] = self._acting_as_user
        if self._csrf_disabled:
            scope[CSRF_SKIP_SCOPE_KEY] = True
        if self._browser:
            _accept_pages(scope)
        if self._password_confirmed:
            scope[SESSION_PASSWORD_CONFIRMED_SCOPE_KEY] = self._clock.now().timestamp()
