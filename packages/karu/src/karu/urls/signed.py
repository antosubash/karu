"""Raw-bytes HMAC-SHA256 URL signing and verification."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import unquote_to_bytes

from karu._internal.errors import ExpiredSignatureError, InvalidSignatureError
from karu._internal.hostpattern import parse_digits
from karu._internal.protocols import Clock, EncrypterProtocol
from karu._internal.signing import sign_message, verify_message
from karu.crypt.types import MissingKeyError
from karu.dates import now as date_now

SIGNATURE_PARAM = "signature"
EXPIRES_PARAM = "expires"
SIGNED_URL_DOMAIN = "signed-url"

_SIG_BYTES = b"signature"
_EXP_BYTES = b"expires"

__all__ = [
    "EXPIRES_PARAM",
    "SIGNATURE_PARAM",
    "SIGNED_URL_DOMAIN",
    "canonical_message",
    "sign_bytes",
    "verify",
]


def _split_raw_query(raw_query: bytes) -> list[tuple[bytes, bytes, bool]]:
    """Split raw query bytes into (key, value, has_equals) without decoding."""
    if not raw_query:
        return []
    pairs: list[tuple[bytes, bytes, bool]] = []
    for chunk in raw_query.split(b"&"):
        if not chunk:
            continue
        key, sep, val = chunk.partition(b"=")
        pairs.append((key, val, bool(sep)))
    return pairs


def _format_pair(key: bytes, val: bytes, has_eq: bool) -> bytes:
    return key + b"=" + val if has_eq else key


def canonical_message(
    raw_path: bytes,
    raw_query: bytes,
    *,
    domain: str = "",
    ignore: Sequence[str] = (),
) -> bytes:
    """Build canonical wire-byte message for HMAC signing (un-decoded path & query).

    ``domain`` is the fixed domain of the route, so its links don't work on another one.
    ``expires`` is always signed, even when listed in ``ignore``. Signatures do not bind the
    HTTP method, so do not share one signed URL across safe and state-changing methods.
    """
    path = raw_path if raw_path else b"/"
    if domain:
        path = f"{domain}\n".encode() + path  # no path can start like this: it begins with "/"
    dropped = {item.encode("utf-8") for item in ignore} - {_EXP_BYTES} | {_SIG_BYTES}
    kept = [pair for pair in _split_raw_query(raw_query) if pair[0] not in dropped]
    kept.sort(key=lambda pair: pair[0])  # repeated keys keep their order, which has a meaning
    if not kept:
        return path
    return path + b"?" + b"&".join(_format_pair(*pair) for pair in kept)


def sign_bytes(
    raw_path: bytes,
    raw_query: bytes,
    encrypter: EncrypterProtocol,
    *,
    domain: str = "",
    ignore: Sequence[str] = (),
) -> str:
    """Compute hex HMAC-SHA256 signature over raw_path and raw_query using active sign key."""
    keys = encrypter.sign_keys(domain=SIGNED_URL_DOMAIN)
    if not keys:
        raise MissingKeyError("No signing key available for signed URLs.")
    return sign_message(keys, canonical_message(raw_path, raw_query, domain=domain, ignore=ignore))


def _parse_expires(raw_val: bytes) -> int:
    try:
        text = raw_val.decode("ascii")
    except UnicodeDecodeError as exc:
        raise InvalidSignatureError("Invalid expires parameter.") from exc
    expires = parse_digits(text)
    if expires is None:
        raise InvalidSignatureError("Invalid expires parameter.")
    return expires


def verify(
    raw_path: str | bytes,
    raw_query: str | bytes,
    *,
    encrypter: EncrypterProtocol,
    clock: Clock | None = None,
    domain: str = "",
    ignore: Sequence[str] = (),
) -> None:
    """Verify HMAC-SHA256 signature on exact raw ASGI path and query bytes.

    Rejects missing/duplicate signature parameters, percent-encoded parameter
    smuggling for signature/expires, duplicate expires parameters, invalid
    MACs, and expired timestamps.
    """
    path_bytes = raw_path.encode("utf-8") if isinstance(raw_path, str) else raw_path
    query_bytes = raw_query.encode("utf-8") if isinstance(raw_query, str) else raw_query
    if not path_bytes:
        path_bytes = b"/"

    keys = encrypter.sign_keys(domain=SIGNED_URL_DOMAIN)
    if not keys:
        raise MissingKeyError("No signing key available for verifying signed URLs.")

    pairs = _split_raw_query(query_bytes)
    signatures: list[bytes] = []
    expiries: list[bytes] = []

    for key, val, has_eq in pairs:
        decoded_key = unquote_to_bytes(key).lower()
        if decoded_key == _SIG_BYTES:
            if key != _SIG_BYTES or not has_eq:
                raise InvalidSignatureError("Malformed signature parameter.")
            signatures.append(val)
        elif decoded_key == _EXP_BYTES:
            if key != _EXP_BYTES or not has_eq:
                raise InvalidSignatureError("Malformed expires parameter.")
            expiries.append(val)

    if len(signatures) == 0:
        raise InvalidSignatureError("Missing URL signature.")
    if len(signatures) > 1:
        raise InvalidSignatureError("Duplicate signature parameter.")
    if len(expiries) > 1:
        raise InvalidSignatureError("Duplicate expires parameter.")

    try:
        provided_sig = signatures[0].decode("ascii")
    except UnicodeDecodeError as exc:
        raise InvalidSignatureError("Invalid signature encoding.") from exc

    message = canonical_message(path_bytes, query_bytes, domain=domain, ignore=ignore)
    if not verify_message(keys, message, provided_sig):
        raise InvalidSignatureError("Invalid signature.")

    if expiries:
        expires_ts = _parse_expires(expiries[0])
        current_dt = clock.now() if clock is not None else date_now()
        if int(current_dt.timestamp()) >= expires_ts:
            raise ExpiredSignatureError("Signature has expired.")
