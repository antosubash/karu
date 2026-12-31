"""Session login: signed session and remember-me proofs, throttled attempts, safe redirects."""

from __future__ import annotations

import hashlib
import math
import secrets
from collections.abc import Sequence
from typing import Any

from karu._internal.clock import clock_timestamp
from karu._internal.errors import TooManyAttemptsError, UnauthorizedError
from karu._internal.json import decode_json, encode_json_str
from karu._internal.scope import current_unit, reading_from_primary, require_app
from karu._internal.security_log import log_security
from karu.auth._login import LOGIN_KEY, login_id, remember_login
from karu.auth._proofs import REMEMBER, SESSION, proves_login, sign_login
from karu.auth.contracts import (
    Authenticatable,
    Users,
    authenticatable_type_error,
    user_type_name,
)
from karu.auth.events import Attempting, LoggedIn, LoggedOut, LoginFailed, LoginThrottled
from karu.auth.via import queue_auth_cookie, set_current_user, user, via_remember
from karu.broadcast.access import disconnect_after_login_ends
from karu.cookie import Cookie
from karu.cookie import forget as forget_cookie
from karu.event.dispatcher import Dispatcher
from karu.hash.hasher import Hasher
from karu.pwa.push_devices import follow_login, forget_device, forget_devices
from karu.rate.limiter import RateLimiter
from karu.reverb.access import identity_key, user_key
from karu.session._resolve import is_still_stored
from karu.session.session import (
    HISTORY_OWNER_KEY,
    SESSION_ACT_AS_SCOPE_KEY,
    SESSION_ACT_AS_TYPE_SCOPE_KEY,
    Session,
)
from karu.strings.ids import ulid
from karu.web.redirect import is_safe_redirect, redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["SessionGuard", "hash_throttle_key", "redirect_intended"]

_DECRYPTED_COOKIES_KEY = "karu.decrypted_cookies"


def hash_throttle_key(email: str, ip_net: str) -> str:
    """Return a SHA-256 hashed login throttle key scoped by email and IPv4/IPv6 /64 network."""
    normalized = f"{email.strip().lower()}|{ip_net}".encode()
    return f"login:{hashlib.sha256(normalized).hexdigest()}"


def _who(u: Authenticatable) -> dict[str, Any]:
    """Name an account in the log by its id, never by what the client typed."""
    return {"user_type": user_type_name(u), "user_id": u.auth_id()}


def redirect_intended(request: Request, fallback: str = "/", *, status: int = 303) -> Response:
    """Pop session 'url.intended' and redirect safely, rejecting open redirects."""
    scheme = "https" if request.is_secure else "http"
    sess = request.session
    candidate = sess.pull("url.intended") if sess is not None else None
    if isinstance(candidate, str) and is_safe_redirect(
        candidate, allowed_host=request.host, allowed_scheme=scheme
    ):
        return redirect(candidate, status=status)
    safe_fallback = (
        fallback
        if is_safe_redirect(fallback, allowed_host=request.host, allowed_scheme=scheme)
        else "/"
    )
    return redirect(safe_fallback, status=status)


def _cookie_security(request: Request) -> tuple[bool, str | None, str]:
    scfg = getattr(getattr(request.app, "config", None), "session", None)
    if scfg is None:
        return request.is_secure, None, "/"
    return (bool(scfg.secure), scfg.domain, str(scfg.path))


def _is_acting_as(request: Request, sess: Session) -> bool:
    """Return True if ``TestClient.acting_as()`` chose the session's user."""
    acting_as = request.scope.get(SESSION_ACT_AS_SCOPE_KEY)
    return acting_as is not None and acting_as == sess.user_id


def _is_login_of(sess: Session, u: object) -> bool:
    """Return True if a user of ``u``'s type logged in to this session, now or long ago."""
    login = sess.get(LOGIN_KEY)
    return isinstance(login, dict) and login.get("type") == user_type_name(u)


def _identity(u: Authenticatable) -> tuple[str, str]:
    return user_type_name(u), str(u.auth_id())


def _is_same_user(a: object, b: object) -> bool:
    if not isinstance(a, Authenticatable) or not isinstance(b, Authenticatable):
        return False
    return _identity(a) == _identity(b)


def _bind_nobody() -> None:
    set_current_user(None)
    remember_login(None, None)


class SessionGuard[U: Authenticatable]:
    """Logs users of one provider in and out of the session, with optional remember-me cookies.

    A login is the user id plus a signed proof of the user's type and current password hash. It
    stops working once the password changes, whatever the session driver.
    """

    def __init__(
        self,
        users: Users[U],
        *,
        hasher: Hasher | None = None,
        rate_limiter: RateLimiter | None = None,
        events: Dispatcher | None = None,
        remember_for: int = 30 * 86400,
        cookie_name: str = "karu_remember",
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._rate_limiter = rate_limiter
        self._events = events
        self._remember_for = max(60, int(remember_for))
        self._cookie_name = cookie_name
        self._queued_key = f"karu_auth_remember_cookie:{cookie_name}"
        # Of this guard alone, because the guards of other users can have the same cookie name.
        self._refused_key = f"karu_auth_remember_refused:{id(self)}"

    def _get_hasher(self) -> Hasher:
        return self._hasher if self._hasher is not None else require_app("SessionGuard").hasher

    def _get_limiter(self, request: Request) -> RateLimiter:
        if self._rate_limiter is not None:
            return self._rate_limiter
        if request.app is not None:
            limiter: RateLimiter = request.app.rate_limiter
            return limiter
        raise RuntimeError("SessionGuard requires a RateLimiter for throttled login.")

    def _get_events(self, request: Request | None = None) -> Dispatcher | None:
        if self._events is not None:
            return self._events
        return getattr(request.app, "events", None) if request is not None else None

    async def _dispatch(self, request: Request | None, event: Any) -> None:
        if (dispatcher := self._get_events(request)) is not None:
            await dispatcher.dispatch(event)

    async def _start_session(
        self, request: Request, u: Authenticatable, *, former_proofs: Sequence[str] = ()
    ) -> None:
        """Bind ``u`` to the session under a new id."""
        sess = request.session
        if sess is None:
            return
        former = self._session_user_key(request)
        if former is not None and former != user_key(u):
            await disconnect_after_login_ends(former)
            sess.forget("auth.password_confirmed_at")
            sess.forget("_two_factor_setup")
        await follow_login(request, user_key(u), login_id(sess))
        sess.regenerate(destroy_old=True)
        sess.user_id = u.auth_id()
        proofs = [sign_login(request, u, SESSION), *former_proofs]
        sess.put(LOGIN_KEY, {"type": user_type_name(u), "proofs": proofs, "id": ulid()})

    def _holds_login(self, request: Request, sess: Session, u: Authenticatable) -> bool:
        """Return True if the session is logged in as ``u``, with the password ``u`` has now."""
        if str(sess.user_id) != str(u.auth_id()):
            return False
        if _is_acting_as(request, sess):
            return request.scope.get(SESSION_ACT_AS_TYPE_SCOPE_KEY) in (None, user_type_name(u))
        return _is_login_of(sess, u) and proves_login(
            request, u, SESSION, sess.get(LOGIN_KEY).get("proofs")
        )

    async def still_holds(self, request: Request, u: Authenticatable) -> bool:
        """Return whether the login that let ``u`` in still counts, by the primary database."""
        with reading_from_primary():
            stored = await self._load_user(u.auth_id())
        if not isinstance(stored, Authenticatable) or not _is_same_user(stored, u):
            return False
        if via_remember():  # its session isn't stored before the end of the request
            return self._is_remembered(request, stored)
        sess = request.session
        if sess is None or not self._holds_login(request, sess, stored):
            return False
        return await is_still_stored(request, sess)

    async def _load_user(self, user_id: int | str) -> U | None:
        found = await self._users.find_by_id(user_id)
        if found is not None and not isinstance(found, Authenticatable):
            raise authenticatable_type_error(found)
        return found

    async def _load_current(self, u: U) -> U:
        """Return ``u`` as the primary database has it. ``u`` itself can come from a replica, or
        hold a password change that was rolled back."""
        if not isinstance(u, Authenticatable):
            raise authenticatable_type_error(u)
        with reading_from_primary():
            stored = await self._load_user(u.auth_id())
        if stored is None:  # deleted meanwhile, or a user of another guard
            raise UnauthorizedError("Authentication required.")
        if type(stored) is not type(u):
            raise TypeError(
                f"This guard's provider loads {type(stored).__name__}, not {type(u).__name__}: "
                f"use the guard for {type(u).__name__}."
            )
        return stored

    async def _session_user(self, request: Request) -> U | None:
        sess = request.session
        if sess is None or sess.user_id is None:
            return None
        found = await self._load_user(sess.user_id)
        if isinstance(found, Authenticatable) and self._holds_login(request, sess, found):
            return found
        if found is None or _is_login_of(sess, found):
            # A replica that lags behind still has the old password hash just after a change.
            with reading_from_primary():
                found = await self._load_user(sess.user_id)
        if not isinstance(found, Authenticatable):
            sess.forget(HISTORY_OWNER_KEY)  # deleted, so the next page clears what the browser has
            return None
        if self._holds_login(request, sess, found):
            return found
        if _is_login_of(sess, found):
            # The password has changed. Keep the session's id: a new one would replace the cookie
            # that a password change running at the same moment is about to send.
            sess.flush()
        return None

    def _read_remember_cookie(self, request: Request) -> dict[str, Any] | None:
        """Return the cookie's contents if ``EncryptCookies`` decrypted it and it is current.

        A cookie that this request has already queued, or forgotten, replaces the one it sent.
        """
        raw = request.cookies.get(self._cookie_name)
        unit = current_unit()
        queued = unit.get_extra(self._queued_key) if unit is not None else None
        if queued is not None:
            return queued or None
        decrypted = unit.get_extra(_DECRYPTED_COOKIES_KEY) if unit is not None else None
        if not raw or not isinstance(decrypted, frozenset) or self._cookie_name not in decrypted:
            return None
        try:
            sent = decode_json(raw)
        except ValueError:
            return None
        if not isinstance(sent, dict) or float(sent.get("expires", 0)) <= clock_timestamp():
            return None
        return sent

    def may_be_remembered(self, request: Request) -> bool:
        """Return True if the request has a remember cookie that this guard hasn't checked yet.

        ``authenticate_request()`` checks it, and then either logs its user in or ignores it.
        """
        unit = current_unit()
        if unit is not None and unit.get_extra(self._refused_key):
            return False
        return self._read_remember_cookie(request) is not None

    def _is_remembered(self, request: Request, u: Authenticatable) -> bool:
        """Return True if the request's remember cookie was issued to ``u`` and still counts."""
        sent = self._read_remember_cookie(request)
        if sent is None or not u.remember_token():
            return False
        return proves_login(request, u, REMEMBER, sent.get("proofs"))

    def _queue_remember_cookie(
        self, request: Request, u: Authenticatable, *, former_proofs: Sequence[str] = ()
    ) -> Cookie:
        value = {
            "id": u.auth_id(),
            "expires": int(clock_timestamp()) + self._remember_for,
            "proofs": [sign_login(request, u, REMEMBER), *former_proofs],
        }
        secure, domain, path = _cookie_security(request)
        cookie = Cookie(
            name=self._cookie_name,
            value=encode_json_str(value),
            max_age=self._remember_for,
            path=path,
            domain=domain,
            secure=secure,
            httponly=True,
            samesite="lax",
        )
        self._queue_cookie(cookie, value)
        return cookie

    def _queue_forget_cookie(self, request: Request) -> Cookie:
        secure, domain, path = _cookie_security(request)
        cookie = forget_cookie(self._cookie_name, path=path, domain=domain, secure=secure)
        self._queue_cookie(cookie, {})
        return cookie

    def _queue_cookie(self, cookie: Cookie, value: dict[str, Any]) -> None:
        queue_auth_cookie(cookie)
        if (unit := current_unit()) is not None:  # from now on it decides, not the request's cookie
            unit.set_extra(self._queued_key, value)

    async def authenticate_request(self, request: Request) -> U | None:
        """Resolve the authenticated user from the session or the encrypted remember cookie."""
        found = await self._session_user(request)
        if found is not None:
            # An earlier guard of this request may have used the cookie to start the session.
            set_current_user(found, remember=via_remember() and _is_same_user(user(), found))
            remember_login(self, found)
            return found

        sent = self._read_remember_cookie(request)
        if sent is None:
            return None
        with reading_from_primary():  # a replica may not know yet that a logout cancelled it
            found = await self._load_user(sent["id"])
        if not isinstance(found, Authenticatable) or not self._is_remembered(request, found):
            if (unit := current_unit()) is not None:
                unit.set_extra(self._refused_key, True)
            return None
        await self._start_session(request, found)
        set_current_user(found, remember=True)
        remember_login(self, found)
        return found

    async def _verify_credentials(
        self, request: Request | None, email: str, password: str, hasher: Hasher
    ) -> U | None:
        with reading_from_primary():  # a replica may still have the password from before a reset
            candidate = await self._users.find_by_email(email)
        if candidate is None:
            await hasher.dummy_check()
            log_security(request, "auth.login.failed")
            await self._dispatch(request, LoginFailed(email=email, user=None))
            return None
        if not isinstance(candidate, Authenticatable):
            raise authenticatable_type_error(candidate)
        checked = candidate.auth_password()
        if await hasher.check(password, checked):
            try:
                current = await self._load_current(candidate)
            except UnauthorizedError:  # deleted during the slow check
                current = None
            # The password can have been replaced meanwhile, too.
            if current is not None and (
                current.auth_password() == checked
                or await hasher.check(password, current.auth_password())
            ):
                return current
        log_security(request, "auth.login.failed", **_who(candidate))
        await self._dispatch(request, LoginFailed(email=email, user=candidate))
        return None

    async def attempt(
        self, request: Request, email: str, password: str, *, remember: bool = False
    ) -> U | None:
        """Verify credentials, run dummy Argon2 check when missing, and log in on success."""
        from karu.auth.two_factor import begin_two_factor_challenge, has_two_factor

        await self._dispatch(request, Attempting(email=email, remember=remember))
        found = await self._verify_credentials(request, email, password, self._get_hasher())
        if found is None:
            return None
        if has_two_factor(found):
            await begin_two_factor_challenge(request, self, found, remember=remember)
        await self._start_login(request, found, found, remember=remember)
        return found

    async def attempt_throttled(
        self,
        request: Request,
        email: str,
        password: str,
        *,
        remember: bool = False,
        max_attempts: int = 5,
        decay_seconds: float = 60.0,
        field: str = "email",
    ) -> U | None:
        """Check and increment SHA-256 IPv6-/64 throttle key BEFORE any hashing work."""
        from karu.auth.two_factor import TwoFactorRequiredError

        limiter = self._get_limiter(request)
        key = hash_throttle_key(email, request.ip_network)
        quota = await limiter.attempt(key, max_attempts, decay_seconds)
        if not quota.allowed:
            if await limiter.first_refusal(key, quota.retry_after):
                log_security(
                    request, "auth.login.throttled", retry_after=math.ceil(quota.retry_after)
                )
            await self._dispatch(
                request, LoginThrottled(email=email, retry_after=quota.retry_after)
            )
            locked = TooManyAttemptsError(
                retry_after=max(1, math.ceil(quota.retry_after)), field=field
            )
            locked.old_input = {field: email}  # the form keeps who is logging in
            raise locked
        try:
            found = await self.attempt(request, email, password, remember=remember)
        except TwoFactorRequiredError:
            await limiter.clear(key)
            raise
        if found is not None:
            await limiter.clear(key)
        return found

    async def login(self, request: Request, u: U, *, remember: bool = False) -> Cookie | None:
        """Log ``u`` into a new session, optionally issue a remember cookie, emit LoggedIn."""
        return await self._start_login(request, u, await self._load_current(u), remember=remember)

    async def _start_login(
        self, request: Request, u: U, stored: U, *, remember: bool
    ) -> Cookie | None:
        """Log ``u`` in with proofs made from ``stored``, the primary's copy of the same user."""
        cookie: Cookie | None = None
        if remember:
            if not stored.remember_token():  # else keep it: other devices rely on it
                await self._users.update_remember_token(stored, secrets.token_urlsafe(32))
            u.set_remember_token(stored.remember_token())
            cookie = self._queue_remember_cookie(request, stored)
        elif self._cookie_name in request.cookies or self._read_remember_cookie(request):
            self._queue_forget_cookie(request)  # it would log its user in again later
        had_login = request.session is not None and request.session.user_id is not None
        former = login_id(request.session)
        await self._start_session(request, stored)
        set_current_user(u, remember=False)
        remember_login(self, u)
        try:
            await self._dispatch(request, LoggedIn(user=u, remember=remember))
        except BaseException:  # a listener refused the login, or ran out of time
            if (sess := request.session) is not None:  # an error response still saves it
                if had_login:
                    sess.invalidate()  # the data belongs to whoever was logged in before
                    await disconnect_after_login_ends(user_key(stored))
                    await forget_device(request, former)
                else:
                    sess.user_id = None
                    sess.forget(LOGIN_KEY)
                    sess.regenerate()
            _bind_nobody()
            self._queue_forget_cookie(request)
            raise
        if request.session is not None:
            request.session.start_over()  # a new login: a logout elsewhere doesn't undo it
        return cookie

    @staticmethod
    def _session_user_key(request: Request) -> str | None:
        """Name who logged in to this session, even if that login no longer counts."""
        sess = request.session
        login = sess.get(LOGIN_KEY) if sess is not None else None
        if sess is None or sess.user_id is None or not isinstance(login, dict):
            return None
        return identity_key(str(login.get("type")), sess.user_id)

    async def logout(self, request: Request) -> Cookie:
        """Log out here and cancel the user's remember cookies on every device.

        Emits LoggedOut. A listener that fails is reported and doesn't undo the logout.
        """
        former = self._session_user_key(request)
        current = await self._logged_in_user(request)
        if current is not None:
            await self._users.update_remember_token(current, None)
        return await self._end_session(request, current, former)

    async def logout_current_device(self, request: Request) -> Cookie:
        """Log out here only: remember cookies on the user's other devices keep working."""
        former = self._session_user_key(request)
        return await self._end_session(request, await self._logged_in_user(request), former)

    async def _logged_in_user(self, request: Request) -> U | None:
        """Return who is logged in here, or was bound by ``via()`` or ``set_current_user()``."""
        bound = user()
        found = await self.authenticate_request(request)
        if found is None and isinstance(bound, Authenticatable):
            with reading_from_primary():
                stored = await self._load_user(bound.auth_id())
            return stored if _is_same_user(stored, bound) else None
        return found

    async def _end_session(self, request: Request, current: U | None, former: str | None) -> Cookie:
        login = login_id(request.session) if request.session is not None else None
        if request.session is not None:
            request.session.invalidate()
        _bind_nobody()
        forget = self._queue_forget_cookie(request)
        for key in {former, user_key(current) if current is not None else None} - {None}:
            await disconnect_after_login_ends(str(key))
            if (pwa := getattr(request.app, "pwa", None)) is not None:
                pwa.forget_forms(str(key))
        await forget_device(request, login)
        try:
            await self._dispatch(request, LoggedOut(user=current))
        except Exception as exc:  # raising here would keep the old session cookie in the browser
            await request.report(exc, listener_for="LoggedOut")
        return forget

    async def logout_other_devices(self, request: Request, current_password: str) -> None:
        """Verify the current password, then log the user out everywhere but here."""
        current = user()
        if current is None or not isinstance(current, Authenticatable):
            raise UnauthorizedError("Authentication required.")
        # The same password gets a new salt, so its hash changes and every other login ends.
        await self._change_password(request, current, current_password, current_password)

    async def validate(self, email: str, password: str, *, hasher: Hasher | None = None) -> bool:
        """Return True iff email and password match a stored user without modifying session."""
        h = hasher if hasher is not None else self._get_hasher()
        return await self._verify_credentials(None, email, password, h) is not None

    async def check_password(self, u: U, password: str, *, hasher: Hasher | None = None) -> bool:
        """Verify password against an authenticated user's stored hash."""
        if not isinstance(u, Authenticatable):
            raise authenticatable_type_error(u)
        h = hasher if hasher is not None else self._get_hasher()
        return await h.check(password, u.auth_password())

    async def update_password(
        self, u: U, new_password: str, *, hasher: Hasher | None = None
    ) -> None:
        """Hash and store ``new_password``, and log ``u`` out everywhere but in this request."""
        h = hasher if hasher is not None else self._get_hasher()
        unit = current_unit()
        await self._replace_password(unit.request if unit is not None else None, u, new_password, h)

    async def change_password(self, u: U, current_password: str, new_password: str) -> None:
        """Like ``update_password()``, but only over ``current_password``.

        Raises ``UnauthorizedError`` if that isn't the password, or if it is replaced meanwhile.
        """
        unit = current_unit()
        request = unit.request if unit is not None else None
        await self._change_password(request, u, current_password, new_password)

    async def _change_password(
        self, request: Request | None, u: U, current_password: str, new_password: str
    ) -> None:
        hasher = self._get_hasher()
        verified = (await self._load_current(u)).auth_password()
        if not await hasher.check(current_password, verified):
            raise UnauthorizedError("Current password is incorrect.")
        await self._replace_password(request, u, new_password, hasher, verified=verified)

    async def _replace_password(
        self,
        request: Request | None,
        u: U,
        password: str,
        hasher: Hasher,
        *,
        verified: str | None = None,
    ) -> None:
        """Store ``password``, unless the hash is no longer the ``verified`` one."""
        sess = request.session if request is not None else None
        hashed = await hasher.make(password)
        stored = await self._load_current(u)
        renewed: list[str] = []
        remembered: list[str] = []
        if request is not None:
            if sess is not None and self._holds_login(request, sess, stored):
                renewed = [sign_login(request, stored, SESSION)]
            if self._is_remembered(request, stored):
                remembered = [sign_login(request, stored, REMEMBER)]
        if not await self._users.update_password(u, hashed, verified=verified):
            raise UnauthorizedError("The password was changed by another request.")
        await self._users.update_remember_token(u, secrets.token_urlsafe(32))
        await disconnect_after_login_ends(user_key(u))
        await forget_devices(user_key(u))
        # The old proofs count again if a transaction around this is rolled back.
        if request is not None and renewed:
            await self._start_session(request, u, former_proofs=renewed)
        if request is not None and remembered:
            self._queue_remember_cookie(request, u, former_proofs=remembered)
