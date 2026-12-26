"""EncryptCookies middleware: decrypt inbound and encrypt outbound cookies with name-bound AAD."""

from __future__ import annotations

from collections.abc import Sequence

from karu._internal.auth_cookies import queue_auth_cookie
from karu._internal.hostpattern import matches_wildcard
from karu._internal.protocols import EncrypterProtocol
from karu._internal.scope import current_unit
from karu.cookie import Cookie
from karu.cookie import decrypt as decrypt_cookie
from karu.cookie import encrypt as encrypt_cookie
from karu.middleware.base import Next
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["EncryptCookies", "leave_readable", "queue_readable_cookie"]

_DECRYPTED_COOKIES_KEY = "karu.decrypted_cookies"
COOKIE_SEALER_KEY = "karu.cookie_sealer"
_PRE_ENCRYPTED_COOKIES_KEY = "karu.pre_encrypted_cookies"


def leave_readable(cookie_name: str) -> None:
    """Have ``EncryptCookies`` send this cookie of the active request as it is."""
    unit = current_unit()
    if unit is not None:
        known = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY) or frozenset()
        unit.set_extra(_PRE_ENCRYPTED_COOKIES_KEY, known | {cookie_name})


def queue_readable_cookie(cookie: Cookie) -> None:
    """Send ``cookie`` with the login's own cookies, for the scripts of the page to read."""
    leave_readable(cookie.name)
    queue_auth_cookie(cookie)


def _matches_any(value: str, patterns: Sequence[str]) -> bool:
    return any(matches_wildcard(value, pattern) for pattern in patterns)


def _resolve_encrypter(
    explicit: EncrypterProtocol | None, request: Request
) -> EncrypterProtocol | None:
    if explicit is not None:
        return explicit
    enc = getattr(request.app, "encrypter", None) if request.app is not None else None
    return enc if isinstance(enc, EncrypterProtocol) else None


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

    async def handle(self, request: Request, next: Next) -> Response:
        encrypter = _resolve_encrypter(self._encrypter, request)
        if encrypter is None:
            raise RuntimeError(
                "EncryptCookies requires an active Encrypter (set APP_KEY or pass encrypter=)."
            )

        decrypted: dict[str, str] = {}
        decrypted_names: set[str] = set()
        for name, raw in request.cookies.items():
            if _matches_any(name, self._except):
                decrypted[name] = raw
                continue
            try:
                decrypted[name] = decrypt_cookie(name, raw, encrypter)
                decrypted_names.add(name)
            except Exception:  # noqa: S112 - drop tampered or AAD-mismatched cookies silently
                continue
        request.replace_cookies(decrypted)

        def seal(cookie: Cookie) -> Cookie:
            if _matches_any(cookie.name, self._except):
                return cookie
            return encrypt_cookie(cookie, encrypter)

        unit = current_unit()
        if unit is not None:
            unit.set_extra(_DECRYPTED_COOKIES_KEY, frozenset(decrypted_names))
            # For cookies added to a response that doesn't come back through here.
            unit.set_extra(COOKIE_SEALER_KEY, seal)

        resp = await next(request)

        pre_encrypted: frozenset[str] = frozenset()
        if unit is not None:
            raw_pre = unit.get_extra(_PRE_ENCRYPTED_COOKIES_KEY)
            if isinstance(raw_pre, frozenset):
                pre_encrypted = raw_pre

        if not resp.cookies:
            return resp
        updated_cookies: list[Cookie] = []
        for item in resp.cookies:
            if item.name in pre_encrypted or (item.max_age == 0 and item.value == ""):
                updated_cookies.append(item)
            else:
                updated_cookies.append(seal(item))
        return resp._clone(cookies=updated_cookies)
