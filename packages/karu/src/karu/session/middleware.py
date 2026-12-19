"""Web security middleware: EncryptCookies, StartSession, and ValidateCSRFToken."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Sequence
from typing import Any, Literal

from karu._internal.errors import CSRFTokenMismatchError, ValidationError
from karu._internal.hostpattern import matches_wildcard
from karu._internal.protocols import EncrypterProtocol
from karu._internal.scope import current_unit
from karu.cookie import Cookie
from karu.cookie import decrypt as decrypt_cookie
from karu.cookie import encrypt as encrypt_cookie
from karu.middleware.base import Next
from karu.session.session import SESSION_SCOPE_KEY, Session, is_valid_session_id
from karu.session.stores import CookieSessionStore, SessionStore
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web.errors import render_error
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["EncryptCookies", "StartSession", "ValidateCSRFToken"]

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DECRYPTED_COOKIES_KEY = "karu.decrypted_cookies"
_PRE_ENCRYPTED_COOKIES_KEY = "karu.pre_encrypted_cookies"


def _matches_any(value: str, patterns: Sequence[str]) -> bool:
    return any(matches_wildcard(value, pattern) for pattern in patterns)


def _matches_path(path: str, patterns: Sequence[str]) -> bool:
    normalized = path.lstrip("/")
    for pattern in patterns:
        pat = pattern.strip().lstrip("/")
        if len(pat) > 1:
            pat = pat.rstrip("/")
        if (pat == "" and normalized == "") or (pat != "" and matches_wildcard(normalized, pat)):
            return True
    return False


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
            return await next(r)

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
        if unit is not None and decrypted_names:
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
        store: SessionStore,
        cfg: Any = None,
        *,
        lottery: tuple[int, int] = (2, 100),
    ) -> None:
        self._store = store
        self._cfg = cfg
        self._lottery = lottery

    def _cookie_settings(
        self, r: Request
    ) -> tuple[str, float, bool, bool, Literal["lax", "strict", "none"], str | None, str]:
        scfg = _session_cfg(self._cfg, r)
        raw_ss = str(getattr(scfg, "same_site", "lax")).lower()
        ss: Literal["lax", "strict", "none"] = (
            "strict" if raw_ss == "strict" else "none" if raw_ss == "none" else "lax"
        )
        return (
            str(getattr(scfg, "cookie", "karu_session")),
            float(getattr(scfg, "lifetime", 7200.0)),
            bool(getattr(scfg, "secure", True)),
            bool(getattr(scfg, "http_only", True)),
            ss,
            getattr(scfg, "domain", None),
            str(getattr(scfg, "path", "/")),
        )

    async def _load_session(self, r: Request, cookie_name: str) -> Session:
        raw_cookie = r.cookies.get(cookie_name)
        unit = current_unit()
        decrypted_names: frozenset[str] = frozenset()
        if unit is not None:
            raw_dec = unit.get_extra(_DECRYPTED_COOKIES_KEY)
            if isinstance(raw_dec, frozenset):
                decrypted_names = raw_dec

        if isinstance(self._store, CookieSessionStore) and raw_cookie:
            decoded = self._store.decode_cookie(
                raw_cookie, already_decrypted=(cookie_name in decrypted_names)
            )
            if decoded is not None:
                sid, data = decoded
                return Session(sid, data)
            return Session()

        if raw_cookie and is_valid_session_id(raw_cookie):
            existing = await self._store.read(raw_cookie)
            if existing is not None:
                return Session(raw_cookie, existing)
        return Session()

    async def _persist_session(
        self,
        r: Request,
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
            await self._store.destroy(old_id)
        data = sess.all()
        max_age = int(lifetime) if lifetime > 0 else None

        if isinstance(self._store, CookieSessionStore):
            cookie = self._store.encode_cookie(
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
            unit = current_unit()
            if unit is not None:
                existing_pre = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY)
                pre_set = set(existing_pre) if isinstance(existing_pre, frozenset) else set()
                pre_set.add(cookie_name)
                unit.set_extra(_PRE_ENCRYPTED_COOKIES_KEY, frozenset(pre_set))
            sess.mark_clean()
            return cookie

        if hasattr(self._store, "write"):
            store_any: Any = self._store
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
                await self._store.write(sess.id, data, lifetime, user_id=sess.user_id)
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
        sess = await self._load_session(r, cookie_name)
        if (unit := current_unit()) is not None:
            unit.set_extra(SESSION_SCOPE_KEY, sess)
        r.attach_session(sess)
        try:
            resp = await next(r)
        except PrecognitionShortCircuit as signal:
            resp = signal.response
        except ValidationError as exc:
            cfg = getattr(r.app, "config", None) if r.app is not None else None
            resp = render_error(
                r, exc, debug=bool(getattr(getattr(cfg, "app", None), "debug", False))
            )
        if r.method == "GET" and not r.expects_json() and resp.status < 400:
            sess.set_previous_url(r.full_url)
        cookie = await self._persist_session(
            r, sess, cookie_name, lifetime, secure, http_only, samesite, domain, path
        )
        odds, out_of = self._lottery
        if odds > 0 and out_of > 0 and secrets.randbelow(out_of) < odds:
            await self._store.gc()
        return resp.with_cookie(cookie)


class ValidateCSRFToken:
    """Validate CSRF token on unsafe methods using constant-time HMAC comparison."""

    def __init__(self, *, except_: Sequence[str] = ()) -> None:
        self._except: tuple[str, ...] = tuple(except_)

    async def _provided_token(self, r: Request) -> str | None:
        header_tok = r.headers.get("x-csrf-token") or r.headers.get("x-xsrf-token")
        if header_tok:
            return header_tok.strip()
        content_type = r.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type in ("application/x-www-form-urlencoded", "multipart/form-data"):
            form = await r.form()
            raw = form.get("_token")
            return raw if isinstance(raw, str) and raw else None
        if content_type == "application/json" or content_type.endswith("+json"):
            try:
                payload = await r.json()
            except Exception:
                return None
            if isinstance(payload, dict):
                raw = payload.get("_token")
                return raw if isinstance(raw, str) and raw else None
        return None

    async def handle(self, r: Request, next: Next) -> Response:
        if r.method in _SAFE_METHODS or _matches_path(r.path, self._except):
            return await next(r)
        sess = r.session
        if sess is None:
            raise CSRFTokenMismatchError("CSRF token mismatch: no active session.")
        provided = await self._provided_token(r)
        expected = sess.token()
        if not provided or not hmac.compare_digest(provided, expected):
            raise CSRFTokenMismatchError()
        return await next(r)
