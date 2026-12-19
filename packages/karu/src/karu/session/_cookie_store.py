"""Stateless encrypted-cookie session store enforcing the 4096-byte Set-Cookie header limit."""

from __future__ import annotations

import time
from typing import Any, Literal

from karu._internal.json import decode_json, encode_json, encode_json_str
from karu._internal.protocols import Clock, EncrypterProtocol
from karu.cookie import Cookie
from karu.cookie import decrypt as decrypt_cookie
from karu.cookie import encrypt as encrypt_cookie
from karu.session.session import SessionTooLargeError, is_valid_session_id

__all__ = ["MAX_COOKIE_HEADER_BYTES", "CookieSessionStore"]

MAX_COOKIE_HEADER_BYTES = 4096
type SameSite = Literal["lax", "strict", "none"]


def _now_ts(clock: Clock | None) -> float:
    return clock.now().timestamp() if clock is not None else time.time()


def _json_roundtrip(data: dict[str, Any]) -> dict[str, Any]:
    decoded = decode_json(encode_json(data))
    if not isinstance(decoded, dict):
        raise TypeError("Session data must serialize to a JSON object.")
    return decoded


class CookieSessionStore:
    """Stateless encrypted-cookie session store enforcing the 4096-byte Set-Cookie header limit."""

    is_cookie_store = True

    def __init__(
        self,
        encrypter: EncrypterProtocol,
        cookie_name: str = "karu_session",
        *,
        max_cookie_bytes: int = MAX_COOKIE_HEADER_BYTES,
        clock: Clock | None = None,
    ) -> None:
        self._encrypter = encrypter
        self.cookie_name = cookie_name
        self._max_cookie_bytes = max_cookie_bytes
        self._clock = clock

    def encode_cookie(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        path: str = "/",
        domain: str | None = None,
        secure: bool = True,
        httponly: bool = True,
        samesite: SameSite = "lax",
        max_age: int | None = None,
    ) -> Cookie:
        """Build an AES-256-GCM encrypted Set-Cookie and reject final headers over 4096 bytes."""
        envelope = {
            "id": session_id,
            "d": _json_roundtrip(data),
            "e": _now_ts(self._clock) + max(0.0, float(lifetime)),
            "u": user_id,
        }
        plain = Cookie(
            name=self.cookie_name,
            value=encode_json_str(envelope),
            max_age=max_age,
            path=path,
            domain=domain,
            secure=secure,
            httponly=httponly,
            samesite=samesite,
        )
        sealed = encrypt_cookie(plain, self._encrypter)
        rendered_len = len(sealed.to_header_value().encode("utf-8"))
        if rendered_len > self._max_cookie_bytes:
            raise SessionTooLargeError(
                f"Encrypted session Set-Cookie header is {rendered_len} bytes "
                f"(exceeds limit of {self._max_cookie_bytes} bytes)."
            )
        return sealed

    def decode_cookie(
        self,
        raw_value: str,
        *,
        already_decrypted: bool = False,
    ) -> tuple[str, dict[str, Any]] | None:
        """Decode a session cookie payload; rejects plaintext unless already_decrypted=True."""
        plaintext = raw_value
        if not already_decrypted:
            try:
                plaintext = decrypt_cookie(self.cookie_name, raw_value, self._encrypter)
            except Exception:
                return None
        try:
            payload = decode_json(plaintext)
        except ValueError:
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("d"), dict):
            return None
        expires_at = payload.get("e")
        if isinstance(expires_at, (int, float)) and float(expires_at) <= _now_ts(self._clock):
            return None
        sid = payload.get("id")
        if not isinstance(sid, str) or not is_valid_session_id(sid):
            return None
        return sid, dict(payload["d"])

    async def read(self, session_id: str) -> dict[str, Any] | None:
        del session_id
        return None

    async def write(
        self,
        session_id: str,
        data: dict[str, Any],
        lifetime: float,
        *,
        user_id: str | int | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        del ip_address, user_agent
        self.encode_cookie(session_id, data, lifetime, user_id=user_id)

    async def destroy(self, session_id: str) -> bool:
        del session_id
        return True

    async def gc(self) -> int:
        return 0
