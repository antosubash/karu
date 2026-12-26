"""The keys and encryption of Web Push; the functions that send need ``karu[push]``."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from functools import cached_property
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec

from karu import dates

__all__ = ["ServerKey", "decode_base64url", "encrypt", "parse_point"]

_TOKEN_LIFETIME = 12 * 3600  # push services refuse more than 24 hours
_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551  # of P-256


def decode_base64url(value: str) -> bytes:
    """Decode base64url as browsers write it, with or without padding."""
    try:
        return base64.b64decode(
            value.rstrip("=") + "=" * (-len(value.rstrip("=")) % 4), b"-_", True
        )
    except (binascii.Error, ValueError):
        raise ValueError("must be base64url") from None


def _encode_base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    from cryptography.hazmat.primitives import serialization  # brings bcrypt, if installed

    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def parse_point(value: bytes) -> ec.EllipticCurvePublicKey:
    """Return the public key, which must be an uncompressed point of the curve P-256."""
    if len(value) != 65:
        raise ValueError("must be an uncompressed P-256 key")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), value)
    except ValueError:
        raise ValueError("must be a point of the curve P-256") from None


@dataclass(frozen=True)
class ServerKey:
    """The key pair (VAPID, RFC 8292) that tells push services which app is sending."""

    private: ec.EllipticCurvePrivateKey

    @classmethod
    def derive(cls, secret: bytes) -> ServerKey:
        """Make the key pair from 32 bytes that were derived from ``APP_KEY`` for this alone."""
        # The order is so close to 2**256 that the remainder favors no key noticeably.
        number = int.from_bytes(secret) % (_ORDER - 1) + 1
        return cls(ec.derive_private_key(number, ec.SECP256R1()))

    @cached_property
    def public(self) -> str:
        """The public key as browsers want it when they subscribe."""
        return _encode_base64url(_point(self.private.public_key()))

    @cached_property
    def _pem(self) -> bytes:
        from cryptography.hazmat.primitives import serialization

        return self.private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    def authorization(self, endpoint: str, contact: str | None) -> str:
        """Return the header that proves to the push service of ``endpoint`` who is sending."""
        from joserfc import jwt
        from joserfc.jwk import ECKey

        url = urlsplit(endpoint)
        claims: dict[str, str | int] = {
            "aud": f"{url.scheme}://{url.netloc}",
            "exp": int(dates.now().timestamp()) + _TOKEN_LIFETIME,
        }
        if contact is not None:
            claims["sub"] = contact
        token = jwt.encode({"typ": "JWT", "alg": "ES256"}, claims, ECKey.import_key(self._pem))
        return f"vapid t={token}, k={self.public}"


def encrypt(message: bytes, *, p256dh: str, auth: str) -> bytes:
    """Encrypt ``message`` (RFC 8291) so that only the browser with these keys can read it."""
    import http_ece

    return http_ece.encrypt(
        message,
        private_key=ec.generate_private_key(ec.SECP256R1()),
        dh=parse_point(decode_base64url(p256dh)),
        auth_secret=decode_base64url(auth),
        version="aes128gcm",
    )
