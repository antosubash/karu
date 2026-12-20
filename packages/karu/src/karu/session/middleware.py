"""Web security middleware: EncryptCookies, StartSession, and ValidateCSRFToken."""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from typing import Any, Literal

from karu._internal.errors import HttpError
from karu._internal.hostpattern import matches_wildcard
from karu._internal.protocols import EncrypterProtocol
from karu._internal.scope import current_unit
from karu.cookie import Cookie
from karu.cookie import decrypt as decrypt_cookie
from karu.cookie import encrypt as encrypt_cookie
from karu.middleware.base import Next
from karu.session._csrf import ValidateCSRFToken
from karu.session._resolve import SESSION_STORE_SCOPE_KEY, resolve_session_store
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

_DECRYPTED_COOKIES_KEY = "karu.decrypted_cookies"
_PRE_ENCRYPTED_COOKIES_KEY = "karu.pre_encrypted_cookies"


def _matches_any(value: str, patterns: Sequence[str]) -> bool:
    return any(matches_wildcard(value, pattern) for pattern in patterns)


def _mark_pre_encrypted(cookie_name: str) -> None:
    unit = current_unit()
    if unit is not None:
        existing_pre = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY)
        pre_set = set(existing_pre) if isinstance(existing_pre, frozenset) else set()
        pre_set.add(cookie_name)
        unit.set_extra(_PRE_ENCRYPTED_COOKIES_KEY, frozenset(pre_set))


def _resolve_encrypter(explicit: EncrypterProtocol | None, r: Request) -> EncrypterProtocol | None:
    if explicit is not None:
        return explicit
    enc = getattr(r.app, "encrypter", None) if r.app is not None else None
    return enc if isinstance(enc, EncrypterProtocol) else None


def _session_cfg(cfg: Any, r: Request) -> Any:
    if cfg is not None:
        return cfg
    app_cfg = getattr(r.app, "config", None) if r.app is not None else None
    return getattr(app_cfg, "session", None)


class EncryptCookies:
    """Decrypt incoming cookies and encrypt outgoing Set-Cookie headers with cookie-name AAD."""

    def __init__(
        self,
        *,
        except_: Sequence[str] = (),
        encrypter: EncrypterProtocol | None = None,
    ) -> None:
        self._except: tuple[str, ...] = tuple(except_)
        self._encrypter = encrypter

    async def handle(self, r: Request, next: Next) -> Response:
        encrypter = _resolve_encrypter(self._encrypter, r)
        if encrypter is None:
            raise RuntimeError(
                "EncryptCookies requires an active Encrypter (set APP_KEY or pass encrypter=)."
            )

        decrypted: dict[str, str] = {}
        decrypted_names: set[str] = set()
        for name, raw in r.cookies.items():
            if _matches_any(name, self._except):
                decrypted[name] = raw
                continue
            try:
                decrypted[name] = decrypt_cookie(name, raw, encrypter)
                decrypted_names.add(name)
            except Exception:  # noqa: S112 - drop tampered or AAD-mismatched cookies silently
                continue
        r.replace_cookies(decrypted)

        unit = current_unit()
        if unit is not None:
            unit.set_extra(_DECRYPTED_COOKIES_KEY, frozenset(decrypted_names))

        resp = await next(r)

        pre_encrypted: frozenset[str] = frozenset()
        if unit is not None:
            raw_pre = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY)
            if isinstance(raw_pre, frozenset):
                pre_encrypted = raw_pre

        if not resp.cookies:
            return resp
        updated_cookies: list[Cookie] = []
        for item in resp.cookies:
            if (
                _matches_any(item.name, self._except)
                or item.name in pre_encrypted
                or (item.max_age == 0 and item.value == "")
            ):
                updated_cookies.append(item)
            else:
                updated_cookies.append(encrypt_cookie(item, encrypter))
        return resp._clone(cookies=updated_cookies)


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

    def _resolve_store(self, r: Request, cookie_name: str) -> SessionStore:
        if self._store is not None:
            if isinstance(r.scope, dict):
                r.scope[SESSION_STORE_SCOPE_KEY] = self._store
            return self._store
        return resolve_session_store(r, _session_cfg(self._cfg, r), cookie_name)

    def _cookie_settings(
        self, r: Request
    ) -> tuple[str, float, bool, bool, Literal["lax", "strict", "none"], str | None, str]:
        scfg = _session_cfg(self._cfg, r)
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

    async def _load_session(self, r: Request, store: SessionStore, cookie_name: str) -> Session:
        raw_cookie = r.cookies.get(cookie_name)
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
        r: Request,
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
            try:
                await store_any.write(
                    sess.id,
                    data,
                    lifetime,
                    user_id=sess.user_id,
                    ip_address=r.ip,
                    user_agent=r.headers.get("user-agent", ""),
                )
            except TypeError:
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

    async def handle(self, r: Request, next: Next) -> Response:
        cookie_name, lifetime, secure, http_only, samesite, domain, path = self._cookie_settings(r)
        store = self._resolve_store(r, cookie_name)
        sess = await self._load_session(r, store, cookie_name)
        if (unit := current_unit()) is not None:
            unit.set_extra(SESSION_SCOPE_KEY, sess)
        acting_as = r.scope.get(SESSION_ACT_AS_SCOPE_KEY) if isinstance(r.scope, dict) else None
        original_uid = sess.user_id
        seeded = isinstance(acting_as, (str, int)) and not isinstance(acting_as, bool)
        if seeded:
            sess.user_id = acting_as  # set only by TestClient.acting_as(); servers never do
        r.attach_session(sess)
        try:
            resp = await next(r)
        except PrecognitionShortCircuit as signal:
            return signal.response
        except HttpError as exc:
            cfg = getattr(r.app, "config", None) if r.app is not None else None
            errors_cfg = getattr(r.app, "_errors", None) if r.app is not None else None
            debug = bool(getattr(getattr(cfg, "app", None), "debug", False))
            resp = await handle_error(r, exc, debug=debug, errors_cfg=errors_cfg)
        if seeded and sess.user_id == acting_as:
            sess.user_id = original_uid  # acting_as() identity is never persisted to the store
        is_inertia = r.headers.get("x-inertia", "").lower() == "true"
        is_inertia_partial = is_inertia and bool(
            r.headers.get("x-inertia-partial-component", "")
            or r.headers.get("x-inertia-partial-data", "")
        )
        if (
            r.method == "GET" and resp.status < 400 and not is_inertia_partial
            and (is_inertia or not r.expects_json())
        ):  # fmt: skip
            sess.set_previous_url(
                format_full_url(r.root, r.raw_path.decode("latin-1"), r.query_string)
            )
        xsrf_token = sess.token()
        cookie = await self._persist_session(
            r, store, sess, cookie_name, lifetime, secure, http_only, samesite, domain, path
        )
        sink = r.scope.get(SESSION_SNAPSHOT_SCOPE_KEY)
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
        return resp.with_cookie(cookie).with_cookie(xsrf_cookie)
