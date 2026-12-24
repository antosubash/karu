"""Web security middleware: EncryptCookies, StartSession, and ValidateCSRFToken."""

from __future__ import annotations

import secrets
from typing import Any, Literal

from karu._internal.auth_cookies import apply_pending_auth_cookies
from karu._internal.errors import HttpError
from karu._internal.scope import current_unit
from karu.cookie import Cookie
from karu.middleware.base import Next
from karu.session._csrf import ValidateCSRFToken
from karu.session._encrypt import (
    _DECRYPTED_COOKIES_KEY,
    _PRE_ENCRYPTED_COOKIES_KEY,
    EncryptCookies,
)
from karu.session._resolve import SESSION_STORE_SCOPE_KEY, resolve_session_store
from karu.session._write import write_accepts_client_meta as _write_accepts_client_meta
from karu.session.session import (
    SESSION_ACT_AS_SCOPE_KEY,
    SESSION_SCOPE_KEY,
    SESSION_SNAPSHOT_SCOPE_KEY,
    Session,
    is_valid_session_id,
)
from karu.session.stores import CookieSessionStore, SessionStore
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web.errors import handle_error
from karu.web.input import format_full_url
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["EncryptCookies", "StartSession", "ValidateCSRFToken"]


def _mark_pre_encrypted(cookie_name: str) -> None:
    unit = current_unit()
    if unit is not None:
        existing_pre = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY)
        pre_set = set(existing_pre) if isinstance(existing_pre, frozenset) else set()
        pre_set.add(cookie_name)
        unit.set_extra(_PRE_ENCRYPTED_COOKIES_KEY, frozenset(pre_set))


def _session_cfg(cfg: Any, request: Request) -> Any:
    if cfg is not None:
        return cfg
    app_cfg = getattr(request.app, "config", None) if request.app is not None else None
    return getattr(app_cfg, "session", None)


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

    def _resolve_store(self, request: Request, cookie_name: str) -> SessionStore:
        if self._store is not None:
            if isinstance(request.scope, dict):
                request.scope[SESSION_STORE_SCOPE_KEY] = self._store
            return self._store
        return resolve_session_store(request, _session_cfg(self._cfg, request), cookie_name)

    def _cookie_settings(
        self, request: Request
    ) -> tuple[str, float, bool, bool, Literal["lax", "strict", "none"], str | None, str]:
        scfg = _session_cfg(self._cfg, request)
        if (raw_ss := str(getattr(scfg, "same_site", "lax")).lower()) == "strict":
            ss: Literal["lax", "strict", "none"] = "strict"
        else:
            ss = "none" if raw_ss == "none" else "lax"
        return (
            str(getattr(scfg, "cookie", "karu_session")),
            float(getattr(scfg, "lifetime", 7200.0)),
            bool(getattr(scfg, "secure", True)),
            bool(getattr(scfg, "http_only", True)),
            ss,
            getattr(scfg, "domain", None),
            str(getattr(scfg, "path", "/")),
        )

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

    async def _persist_session(
        self,
        request: Request,
        store: SessionStore,
        sess: Session,
        cookie_name: str,
        lifetime: float,
        secure: bool,
        http_only: bool,
        samesite: Literal["lax", "strict", "none"],
        domain: str | None,
        path: str,
    ) -> Cookie:
        sess.age_flash_data()
        for old_id in sess.old_ids:
            await store.destroy(old_id)
        data = sess.all()
        max_age = int(lifetime) if lifetime > 0 else None

        if isinstance(store, CookieSessionStore):
            cookie = store.encode_cookie(
                sess.id,
                data,
                lifetime,
                user_id=sess.user_id,
                path=path,
                domain=domain,
                secure=secure,
                httponly=http_only,
                samesite=samesite,
                max_age=max_age,
            )
            _mark_pre_encrypted(cookie_name)
            sess.mark_clean()
            return cookie

        if hasattr(store, "write"):
            store_any: Any = store
            if _write_accepts_client_meta(type(store)):
                await store_any.write(
                    sess.id,
                    data,
                    lifetime,
                    user_id=sess.user_id,
                    ip_address=request.ip,
                    user_agent=request.headers.get("user-agent", ""),
                )
            else:
                await store.write(sess.id, data, lifetime, user_id=sess.user_id)
        sess.mark_clean()
        return Cookie(
            name=cookie_name,
            value=sess.id,
            max_age=max_age,
            path=path,
            domain=domain,
            secure=secure,
            httponly=http_only,
            samesite=samesite,
        )

    async def handle(self, request: Request, next: Next) -> Response:
        cookie_name, lifetime, secure, http_only, samesite, domain, path = self._cookie_settings(
            request
        )
        store = self._resolve_store(request, cookie_name)
        sess = await self._load_session(request, store, cookie_name)
        if (unit := current_unit()) is not None:
            unit.set_extra(SESSION_SCOPE_KEY, sess)
        acting_as = (
            request.scope.get(SESSION_ACT_AS_SCOPE_KEY) if isinstance(request.scope, dict) else None
        )
        original_uid = sess.user_id
        seeded = isinstance(acting_as, (str, int)) and not isinstance(acting_as, bool)
        if seeded:
            sess.user_id = acting_as  # set only by TestClient.acting_as(); servers never do
        request.attach_session(sess)
        try:
            resp = await next(request)
        except PrecognitionShortCircuit as signal:
            return signal.response
        except HttpError as exc:
            cfg = getattr(request.app, "config", None) if request.app is not None else None
            errors_cfg = getattr(request.app, "_errors", None) if request.app is not None else None
            debug = bool(getattr(getattr(cfg, "app", None), "debug", False))
            resp = await handle_error(request, exc, debug=debug, errors_cfg=errors_cfg)
        if seeded and sess.user_id == acting_as:
            sess.user_id = original_uid  # acting_as() identity is never persisted to the store
        is_inertia = request.headers.get("x-inertia", "").lower() == "true"
        is_inertia_partial = is_inertia and bool(
            request.headers.get("x-inertia-partial-component", "")
            or request.headers.get("x-inertia-partial-data", "")
        )
        if (
            request.method == "GET" and resp.status < 400 and not is_inertia_partial
            and (is_inertia or not request.expects_json())
        ):  # fmt: skip
            sess.set_previous_url(
                format_full_url(
                    request.root, request.raw_path.decode("latin-1"), request.query_string
                )
            )
        xsrf_token = sess.token()
        cookie = await self._persist_session(
            request, store, sess, cookie_name, lifetime, secure, http_only, samesite, domain, path
        )
        sink = request.scope.get(SESSION_SNAPSHOT_SCOPE_KEY)
        if isinstance(sink, dict):
            sink["data"] = sess.all()
        xsrf_cookie = Cookie(
            name="XSRF-TOKEN",
            value=xsrf_token,
            max_age=int(lifetime) if lifetime > 0 else None,
            path=path,
            domain=domain,
            secure=secure,
            httponly=False,
            samesite=samesite,
        )
        _mark_pre_encrypted("XSRF-TOKEN")
        odds, out_of = self._lottery
        if odds > 0 and out_of > 0 and secrets.randbelow(out_of) < odds:
            await store.gc()
        return apply_pending_auth_cookies(resp).with_cookie(cookie).with_cookie(xsrf_cookie)
