"""Web security middleware: EncryptCookies, StartSession, and ValidateCSRFToken."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any

from karu._internal.auth_cookies import apply_pending_auth_cookies, discard_auth_cookies
from karu._internal.errors import HttpError
from karu._internal.scope import current_unit
from karu.cookie import Cookie, SameSite
from karu.middleware.base import Next
from karu.session._csrf import ValidateCSRFToken
from karu.session._encrypt import (
    _DECRYPTED_COOKIES_KEY,
    EncryptCookies,
    leave_readable,
)
from karu.session._resolve import SESSION_STORE_SCOPE_KEY, resolve_session_store
from karu.session.session import (
    SESSION_ACT_AS_SCOPE_KEY,
    SESSION_PASSWORD_CONFIRMED_SCOPE_KEY,
    SESSION_SCOPE_KEY,
    SESSION_SNAPSHOT_SCOPE_KEY,
    Session,
    SessionTooLargeError,
    is_valid_session_id,
)
from karu.session.stores import CookieSessionStore, SessionStore
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web.request import Request
from karu.web.response import Response

__all__ = [
    "QUEUED_HEADER",
    "SESSION_MIDDLEWARE_KEY",
    "EncryptCookies",
    "StartSession",
    "ValidateCSRFToken",
    "has_unread_session",
    "leave_session_alone",
]

SESSION_MIDDLEWARE_KEY = "karu.session_middleware"
_LEAVE_ALONE_KEY = "karu.session_left_alone"
QUEUED_HEADER = "X-Karu-Queued"
"""Sent by Karu's service worker with a form that has waited for a connection. It is ``awaited``
while the page of the form is still there to go where the answer leads."""
_LOCATION_HEADER = "X-Karu-Location"
"""Where an awaited form leads. A worker can't read that from a redirect."""


def _readable_redirect(resp: Response) -> Response:
    location = resp.headers.get("location")
    if location is None or not 300 <= resp.status < 400:
        return resp
    resp = resp.with_status(204).with_body(b"").with_header(_LOCATION_HEADER, location)
    del resp.headers["location"]
    return resp


def has_unread_session(request: Request) -> bool:
    """Return True if the visitor sent a session cookie that led to no stored session.

    It has expired, or this route reads sessions in another way than the one that made it.
    """
    unit = current_unit()
    used = unit.get_extra(SESSION_MIDDLEWARE_KEY) if unit is not None else None
    if request.session is None or not isinstance(used, StartSession):
        return False
    name = _CookieSettings.from_config(_session_cfg(used._cfg, request)).name
    return request.session.loaded_id is None and bool(request.sent_cookies().get(name))


def leave_session_alone() -> None:
    """Have ``StartSession`` neither store the active request's session nor send its cookies."""
    if (unit := current_unit()) is not None:
        unit.set_extra(_LEAVE_ALONE_KEY, True)


def _session_cfg(cfg: Any, request: Request) -> Any:
    if cfg is not None:
        return cfg
    app_cfg = getattr(request.app, "config", None) if request.app is not None else None
    return getattr(app_cfg, "session", None)


@dataclass(frozen=True, slots=True)
class _CookieSettings:
    """Attributes shared by the session cookie and the readable ``XSRF-TOKEN`` cookie."""

    name: str
    lifetime: float
    secure: bool
    http_only: bool
    samesite: SameSite
    domain: str | None
    path: str

    @classmethod
    def from_config(cls, scfg: Any) -> _CookieSettings:
        raw = str(getattr(scfg, "same_site", "lax")).lower()
        return cls(
            name=str(getattr(scfg, "cookie", "karu_session")),
            lifetime=float(getattr(scfg, "lifetime", 7200.0)),
            secure=bool(getattr(scfg, "secure", True)),
            http_only=bool(getattr(scfg, "http_only", True)),
            samesite="strict" if raw == "strict" else "none" if raw == "none" else "lax",
            domain=getattr(scfg, "domain", None),
            path=str(getattr(scfg, "path", "/")),
        )

    @property
    def max_age(self) -> int | None:
        return int(self.lifetime) if self.lifetime > 0 else None

    def cookie(self, name: str, value: str, *, http_only: bool) -> Cookie:
        return Cookie(
            name=name,
            value=value,
            max_age=self.max_age,
            path=self.path,
            domain=self.domain,
            secure=self.secure,
            httponly=http_only,
            samesite=self.samesite,
        )


class StartSession:
    """Load, attach, age flash data, persist, and emit the session cookie for each request."""

    def __init__(
        self,
        store: SessionStore | None = None,
        cfg: Any = None,
        *,
        lottery: tuple[int, int] = (2, 100),
    ) -> None:
        self._store = store
        self._cfg = cfg
        self._lottery = lottery
        self._cached_scfg: Any = None
        self._cached_settings: _CookieSettings | None = None

    def _cookie_settings(self, request: Request) -> _CookieSettings:
        scfg = _session_cfg(self._cfg, request)
        if scfg is not None and scfg is self._cached_scfg and self._cached_settings is not None:
            return self._cached_settings
        settings = _CookieSettings.from_config(scfg)
        params = getattr(type(scfg), "__dataclass_params__", None)
        if params is not None and getattr(params, "frozen", False):
            self._cached_scfg = scfg
            self._cached_settings = settings
        return settings

    def is_same_as(self, other: StartSession) -> bool:
        """Return True if both find the same session of a visitor."""
        return type(self) is type(other) and self._store is other._store and self._cfg == other._cfg

    def cookie_path(self, default_config: Any) -> str:
        """The path that browsers send the session cookie to."""
        cfg = self._cfg if self._cfg is not None else default_config
        return _CookieSettings.from_config(cfg).path

    def _resolve_store(self, request: Request, cookie_name: str) -> SessionStore:
        if self._store is not None:
            if isinstance(request.scope, dict):
                request.scope[SESSION_STORE_SCOPE_KEY] = self._store
            return self._store
        return resolve_session_store(request, _session_cfg(self._cfg, request), cookie_name)

    async def _load_session(
        self, request: Request, store: SessionStore, cookie_name: str
    ) -> Session:
        raw_cookie = request.cookies.get(cookie_name)
        unit = current_unit()
        decrypted_names: frozenset[str] = frozenset()
        if unit is not None:
            raw_dec = unit.get_extra(_DECRYPTED_COOKIES_KEY)
            if isinstance(raw_dec, frozenset):
                decrypted_names = raw_dec

        if isinstance(store, CookieSessionStore) and raw_cookie:
            decoded = store.decode_cookie(
                raw_cookie, already_decrypted=(cookie_name in decrypted_names)
            )
            if decoded is not None:
                sid, data = decoded
                return Session(sid, data)
            return Session()

        if raw_cookie and is_valid_session_id(raw_cookie):
            existing = await store.read(raw_cookie)
            if existing is not None:
                return Session(raw_cookie, existing)
        return Session()

    @staticmethod
    def _sealed_cookie(
        store: CookieSessionStore, sess: Session, settings: _CookieSettings
    ) -> Cookie:
        return store.encode_cookie(
            sess.id,
            sess.all(),
            settings.lifetime,
            user_id=sess.user_id,
            path=settings.path,
            domain=settings.domain,
            secure=settings.secure,
            httponly=settings.http_only,
            samesite=settings.samesite,
            max_age=settings.max_age,
        )

    async def _persist_session(
        self, request: Request, store: SessionStore, sess: Session, settings: _CookieSettings
    ) -> Cookie | None:
        """Store the session and return its cookie, or None if it was destroyed meanwhile."""
        sess.age_flash_data()

        if isinstance(store, CookieSessionStore):
            try:
                cookie = self._sealed_cookie(store, sess, settings)
            except SessionTooLargeError:
                if not sess.drop_old_input():
                    raise
                cookie = self._sealed_cookie(store, sess, settings)  # the errors still show
            leave_readable(settings.name)
        else:
            for old_id in sess.old_ids:
                if not await store.destroy(old_id) and old_id == sess.loaded_id:
                    return None
            written = await store.write(
                sess.id,
                sess.all(),
                settings.lifetime,
                existing=sess.is_stored,
                user_id=sess.user_id,
                ip_address=request.ip,
                user_agent=request.headers.get("user-agent", ""),
            )
            if not written:
                return None
            cookie = settings.cookie(settings.name, sess.id, http_only=settings.http_only)
        sess.mark_clean()
        return cookie

    async def handle(self, request: Request, next: Next) -> Response:
        if request.is_shareable:  # the page is for everyone, so it gets no one's session
            return await next(request)
        settings = self._cookie_settings(request)
        store = self._resolve_store(request, settings.name)
        sess = await self._load_session(request, store, settings.name)
        if (unit := current_unit()) is not None:
            unit.set_extra(SESSION_SCOPE_KEY, sess)
            unit.set_extra(SESSION_MIDDLEWARE_KEY, self)
        acting_as = (
            request.scope.get(SESSION_ACT_AS_SCOPE_KEY) if isinstance(request.scope, dict) else None
        )
        awaited = request.headers.get(QUEUED_HEADER) == "awaited"
        queued = QUEUED_HEADER in request.headers and not awaited
        flashed, session_id = (sess.flashed() if queued else {}), sess.id
        original_uid = sess.user_id
        seeded = isinstance(acting_as, (str, int)) and not isinstance(acting_as, bool)
        if seeded:
            sess.user_id = acting_as  # set only by TestClient.acting_as(); servers never do
        confirmed_ts = (
            request.scope.get(SESSION_PASSWORD_CONFIRMED_SCOPE_KEY)
            if isinstance(request.scope, dict)
            else None
        )
        seeded_confirmed = confirmed_ts is not None
        had_confirmed = "auth.password_confirmed_at" in sess
        original_confirmed = sess.get("auth.password_confirmed_at")
        if seeded_confirmed:
            sess.put("auth.password_confirmed_at", float(confirmed_ts))
        request.attach_session(sess)
        try:
            resp = await next(request)
        except PrecognitionShortCircuit as signal:
            return signal.response
        except HttpError as exc:
            from karu.web.errors import handle_error

            cfg = getattr(request.app, "config", None) if request.app is not None else None
            errors_cfg = getattr(request.app, "_errors", None) if request.app is not None else None
            debug = bool(getattr(getattr(cfg, "app", None), "debug", False))
            resp = await handle_error(request, exc, debug=debug, errors_cfg=errors_cfg)
        if unit is not None and unit.get_extra(_LEAVE_ALONE_KEY):
            return resp
        if seeded and sess.user_id == acting_as:
            sess.user_id = original_uid  # acting_as() identity is never persisted to the store
        if seeded_confirmed and sess.get("auth.password_confirmed_at") == float(confirmed_ts):
            if had_confirmed:
                sess.put("auth.password_confirmed_at", original_confirmed)
            else:
                sess.forget("auth.password_confirmed_at")
        is_inertia_partial = request.is_inertia and bool(
            request.headers.get("x-inertia-partial-component", "")
            or request.headers.get("x-inertia-partial-data", "")
        )
        if (
            request.method == "GET" and resp.status < 400 and not is_inertia_partial
            and (request.is_inertia or not request.expects_json())
        ):  # fmt: skip
            sess.set_previous_url(request.full_url)
        if awaited:
            resp = _readable_redirect(resp)
        if queued:  # nobody sees this answer, so messages wait for a page, and its own are dropped
            sess.flash_only(flashed if sess.id == session_id else {})
        xsrf_token = sess.token()
        cookie = await self._persist_session(request, store, sess, settings)
        sink = request.scope.get(SESSION_SNAPSHOT_SCOPE_KEY)
        if isinstance(sink, dict):
            sink["data"] = sess.all()
        odds, out_of = self._lottery
        if odds > 0 and out_of > 0 and secrets.randbelow(out_of) < odds:
            await store.gc()
        if cookie is None:  # logged out by another request: keep the cookies that one has set
            discard_auth_cookies(resp)
            return resp
        resp = apply_pending_auth_cookies(resp)
        leave_readable("XSRF-TOKEN")
        xsrf_cookie = settings.cookie("XSRF-TOKEN", xsrf_token, http_only=False)
        return resp.with_cookie(cookie).with_cookie(xsrf_cookie)
