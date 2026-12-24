"""SessionGuard with SHA-256 remember-me tokens, constant-time throttling, and safe redirects."""

from __future__ import annotations

import hashlib
import math
import secrets
from typing import Any

from karu._internal.errors import TooManyAttemptsError, UnauthorizedError
from karu._internal.scope import current_unit
from karu.auth.contracts import Authenticatable, Users, authenticatable_type_error
from karu.auth.events import Attempting, LoggedIn, LoggedOut, LoginFailed, LoginThrottled
from karu.auth.via import AUTH_USER_SCOPE_KEY, queue_auth_cookie, set_current_user, user
from karu.cookie import Cookie
from karu.cookie import forget as forget_cookie
from karu.event.dispatcher import Dispatcher
from karu.hash.hasher import Hasher
from karu.rate.limiter import RateLimiter
from karu.web.redirect import is_safe_redirect, redirect
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["SessionGuard", "hash_throttle_key", "redirect_intended"]

_DECRYPTED_COOKIES_KEY = "karu.decrypted_cookies"


def hash_throttle_key(email: str, ip_net: str) -> str:
    """Return a SHA-256 hashed login throttle key scoped by email and IPv4/IPv6 /64 network."""
    normalized = f"{email.strip().lower()}|{ip_net}".encode()
    return f"login:{hashlib.sha256(normalized).hexdigest()}"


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


def _parse_remember_cookie(raw: str) -> tuple[str, str] | None:
    uid, sep, token = raw.partition("|")
    return (uid, token) if sep and uid and token else None


class SessionGuard[U]:
    """Session auth guard with Argon2id dummy checks and SHA-256 remember cookies."""

    def __init__(
        self,
        users: Users[U],
        *,
        hasher: Hasher | None = None,
        rate_limiter: RateLimiter | None = None,
        events: Dispatcher | None = None,
        remember_for: int = 30 * 86400,
        cookie_name: str = "karu_remember",
        session_store: Any = None,
    ) -> None:
        self._users = users
        self._hasher = hasher
        self._rate_limiter = rate_limiter
        self._events = events
        self._remember_for = max(60, int(remember_for))
        self._cookie_name = cookie_name
        self._session_store = session_store

    def _get_hasher(self, request: Request | None = None) -> Hasher:
        if self._hasher is not None:
            return self._hasher
        if request is not None and request.app is not None:
            h: Hasher = request.app.hasher
            return h
        raise RuntimeError("SessionGuard requires a Hasher (pass hasher= or attach to an App).")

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

    def _get_session_store(self, request: Request) -> Any:
        if self._session_store is not None:
            return self._session_store
        from karu.session._resolve import request_session_store

        return request_session_store(request)

    def _read_remember_cookie(self, request: Request) -> tuple[str, str] | None:
        raw = request.cookies.get(self._cookie_name)
        if not raw:
            return None
        unit = current_unit()
        if unit is None:
            return None
        dec = unit.get_extra(_DECRYPTED_COOKIES_KEY)
        if not isinstance(dec, frozenset) or self._cookie_name not in dec:
            return None
        return _parse_remember_cookie(raw)

    def _make_remember_cookie(self, request: Request, user_id: int | str, raw_token: str) -> Cookie:
        secure, domain, path = _cookie_security(request)
        return Cookie(
            name=self._cookie_name,
            value=f"{user_id}|{raw_token}",
            max_age=self._remember_for,
            path=path,
            domain=domain,
            secure=secure,
            httponly=True,
            samesite="lax",
        )

    def _make_forget_cookie(self, request: Request) -> Cookie:
        secure, domain, path = _cookie_security(request)
        return forget_cookie(self._cookie_name, path=path, domain=domain, secure=secure)

    async def authenticate_request(self, request: Request) -> U | None:
        """Resolve the authenticated user from session ID or encrypted remember-me cookie."""
        sess = request.session
        if sess is not None and sess.user_id is not None:
            found = await self._users.find_by_id(sess.user_id)
            if found is not None:
                set_current_user(found, remember=False)
                return found

        remembered = self._read_remember_cookie(request)
        if remembered is None:
            return None
        uid, raw_token = remembered
        found = await self._users.find_by_remember_token(uid, raw_token)
        if found is None:
            return None
        if sess is not None and isinstance(found, Authenticatable):
            sess.regenerate(destroy_old=True)
            sess.user_id = found.auth_id()
        set_current_user(found, remember=True)
        return found

    async def _verify_credentials(
        self, request: Request | None, email: str, password: str, hasher: Hasher
    ) -> U | None:
        candidate = await self._users.find_by_email(email)
        if candidate is None:
            await hasher.dummy_check()
            await self._dispatch(request, LoginFailed(email=email, user=None))
            return None
        if not isinstance(candidate, Authenticatable):
            raise authenticatable_type_error(candidate)
        if not await hasher.check(password, candidate.auth_password()):
            await self._dispatch(request, LoginFailed(email=email, user=candidate))
            return None
        return candidate

    async def attempt(
        self, request: Request, email: str, password: str, *, remember: bool = False
    ) -> U | None:
        """Verify credentials, run dummy Argon2 check when missing, and log in on success."""
        await self._dispatch(request, Attempting(email=email, remember=remember))
        found = await self._verify_credentials(request, email, password, self._get_hasher(request))
        if found is None:
            return None
        await self.login(request, found, remember=remember)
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
    ) -> U | None:
        """Check and increment SHA-256 IPv6-/64 throttle key BEFORE any hashing work."""
        limiter = self._get_limiter(request)
        key = hash_throttle_key(email, request.ip_network)
        quota = await limiter.attempt(key, max_attempts, decay_seconds)
        if not quota.allowed:
            await self._dispatch(
                request, LoginThrottled(email=email, retry_after=quota.retry_after)
            )
            raise TooManyAttemptsError(retry_after=max(1, math.ceil(quota.retry_after)))
        found = await self.attempt(request, email, password, remember=remember)
        if found is not None:
            await limiter.clear(key)
        return found

    async def login(self, request: Request, u: U, *, remember: bool = False) -> Cookie | None:
        """Regenerate session, bind user, optionally rotate remember cookie, emit LoggedIn."""
        if not isinstance(u, Authenticatable):
            raise authenticatable_type_error(u)
        sess = request.session
        if sess is not None:
            sess.regenerate(destroy_old=True)
            sess.user_id = u.auth_id()
        cookie: Cookie | None = None
        if remember:
            raw_token = secrets.token_urlsafe(32)
            await self._users.update_remember_token(u, raw_token)
            cookie = self._make_remember_cookie(request, u.auth_id(), raw_token)
            queue_auth_cookie(cookie)
        set_current_user(u, remember=False)
        await self._dispatch(request, LoggedIn(user=u, remember=remember))
        return cookie

    async def logout(self, request: Request) -> Cookie:
        """Invalidate current session, rotate remember token, clear user, emit LoggedOut."""
        current = user()
        if current is None and request.session is not None and request.session.user_id is not None:
            current = await self._users.find_by_id(request.session.user_id)
        if current is not None and isinstance(current, Authenticatable):
            await self._users.update_remember_token(current, None)
        if request.session is not None:
            request.session.invalidate()
        set_current_user(None)
        forget = self._make_forget_cookie(request)
        queue_auth_cookie(forget)
        await self._dispatch(request, LoggedOut(user=current))
        return forget

    async def logout_current_device(self, request: Request) -> Cookie:
        """Log out only the active device session and clear its remember cookie."""
        return await self.logout(request)

    async def logout_other_devices(
        self,
        request: Request,
        current_password: str,
        *,
        session_store: Any = None,
    ) -> int:
        """Verify current password, rotate remember token, and revoke all other sessions."""
        unit = current_unit()
        current = unit.get_extra(AUTH_USER_SCOPE_KEY) if unit is not None else None
        if current is None or not isinstance(current, Authenticatable):
            raise UnauthorizedError("Authentication required.")
        if not await self.check_password(
            current, current_password, hasher=self._get_hasher(request)
        ):
            raise UnauthorizedError("Current password is incorrect.")
        await self._users.update_remember_token(current, secrets.token_urlsafe(32))
        store = session_store if session_store is not None else self._get_session_store(request)
        invalidated = 0
        sess = request.session
        if store is not None and callable(getattr(store, "invalidate_user_sessions", None)):
            invalidated = int(await store.invalidate_user_sessions(current.auth_id()))
        if sess is not None:
            sess.regenerate(destroy_old=True)
            sess.user_id = current.auth_id()
            if store is not None and callable(getattr(store, "write", None)):
                app_cfg = getattr(request.app, "config", None) if request.app is not None else None
                lifetime = float(getattr(getattr(app_cfg, "session", None), "lifetime", 7200.0))
                await store.write(sess.id, sess.all(), lifetime, user_id=current.auth_id())
        return invalidated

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
        """Hash new_password, persist it, and rotate remember_token via the Users provider."""
        h = hasher if hasher is not None else self._get_hasher()
        hashed = await h.make(new_password)
        await self._users.update_password(u, hashed)
        await self._users.update_remember_token(u, secrets.token_urlsafe(32))
