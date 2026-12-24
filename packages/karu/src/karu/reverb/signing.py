"""Channel auth tokens binding a socket id, channel, presence data and the access they prove."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from karu._internal.signing import sign_message, verify_message
from karu.reverb.access import Access

__all__ = ["CHANNEL_AUTH_DOMAIN", "ChannelAuthSigner", "signer_for"]

CHANNEL_AUTH_DOMAIN = "broadcast-channel-auth"


class ChannelAuthSigner:
    """Sign and verify that ``access`` may use a channel on one socket, with app subkeys.

    A token is ``<signature>.<microseconds>.<user key>``. The first key signs; every key verifies
    (APP_PREVIOUS_KEYS rotation).
    """

    __slots__ = ("_keys",)

    def __init__(self, keys: Sequence[bytes]) -> None:
        if not keys:
            raise ValueError("ChannelAuthSigner requires at least one key.")
        self._keys = tuple(keys)

    @staticmethod
    def _message(claims: str, socket_id: str, channel: str, channel_data: str | None) -> bytes:
        parts = [claims, socket_id, channel]  # none of them can contain a colon
        if channel_data is not None:
            parts.append(channel_data)
        return ":".join(parts).encode()

    def sign(
        self, socket_id: str, channel: str, channel_data: str | None = None, *, access: Access
    ) -> str:
        claims = f"{round(access.checked_at * 1_000_000)}.{access.user}"
        message = self._message(claims, socket_id, channel, channel_data)
        return f"{sign_message(self._keys, message)}.{claims}"

    def verify(
        self, token: object, socket_id: str, channel: str, channel_data: str | None = None
    ) -> Access | None:
        """Return the access the token was signed for, or None if it wasn't signed for this."""
        if not isinstance(token, str) or not token.isascii():
            return None
        signature, _, claims = token.partition(".")
        message = self._message(claims, socket_id, channel, channel_data)
        if not verify_message(self._keys, message, signature):
            return None
        checked_at, _, user = claims.partition(".")
        return Access(user, int(checked_at) / 1_000_000)


def signer_for(app: Any) -> ChannelAuthSigner | None:
    """Return a signer derived from the App's Encrypter (None when APP_KEY is unset)."""
    encrypter = getattr(app, "encrypter", None)
    sign_keys = getattr(encrypter, "sign_keys", None)
    if not callable(sign_keys):
        return None
    return ChannelAuthSigner(sign_keys(domain=CHANNEL_AUTH_DOMAIN))
