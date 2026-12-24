"""HMAC-SHA256 channel auth tokens binding a socket id, channel, and presence channel_data."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence
from typing import Any

__all__ = ["CHANNEL_AUTH_DOMAIN", "ChannelAuthSigner", "signer_for"]

CHANNEL_AUTH_DOMAIN = "broadcast-channel-auth"


class ChannelAuthSigner:
    """Sign/verify ``socket_id:channel[:channel_data]`` with HKDF-derived app subkeys.

    The first key signs; every key verifies (APP_PREVIOUS_KEYS rotation).
    """

    __slots__ = ("_keys",)

    def __init__(self, keys: Sequence[bytes]) -> None:
        if not keys:
            raise ValueError("ChannelAuthSigner requires at least one key.")
        self._keys = tuple(keys)

    @staticmethod
    def _message(socket_id: str, channel: str, channel_data: str | None) -> bytes:
        parts = [socket_id, channel] if channel_data is None else [socket_id, channel, channel_data]
        return ":".join(parts).encode()

    def sign(self, socket_id: str, channel: str, channel_data: str | None = None) -> str:
        msg = self._message(socket_id, channel, channel_data)
        return hmac.new(self._keys[0], msg, hashlib.sha256).hexdigest()

    def verify(
        self, token: object, socket_id: str, channel: str, channel_data: str | None = None
    ) -> bool:
        if not isinstance(token, str) or not token.isascii():  # compare_digest refuses the rest
            return False
        msg = self._message(socket_id, channel, channel_data)
        return any(
            hmac.compare_digest(hmac.new(key, msg, hashlib.sha256).hexdigest(), token)
            for key in self._keys
        )


def signer_for(app: Any) -> ChannelAuthSigner | None:
    """Return a signer derived from the App's Encrypter (None when APP_KEY is unset)."""
    encrypter = getattr(app, "encrypter", None)
    sign_keys = getattr(encrypter, "sign_keys", None)
    if not callable(sign_keys):
        return None
    return ChannelAuthSigner(sign_keys(domain=CHANNEL_AUTH_DOMAIN))
