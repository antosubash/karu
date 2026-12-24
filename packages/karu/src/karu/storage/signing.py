"""HMAC-SHA256 signing, verification, and safe Content-Disposition for storage URLs."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, unquote_plus, unquote_to_bytes, urlencode, urlsplit

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.crypt.types import MissingKeyError
from karu.dates import now as date_now
from karu.storage.contracts import (
    ExpiredSignatureError,
    InvalidSignatureError,
    SignedRequest,
    VerifiedStorageSignature,
)
from karu.storage.path_safety import normalize_storage_path

STORAGE_URL_DOMAIN = "storage-url"

_RESERVED_PARAMS = frozenset({b"signature", b"expires", b"filename", b"content_type"})
_MAX_EXPIRES_DIGITS = 12

__all__ = [
    "STORAGE_URL_DOMAIN",
    "build_storage_url",
    "has_signature",
    "normalize_url_prefix",
    "safe_content_disposition",
    "sign_storage_request",
    "split_storage_url",
    "verify_storage_request",
]


def safe_content_disposition(filename: str, *, disposition: str = "attachment") -> str:
    """Build an RFC 6266 Content-Disposition header immune to header injection."""
    cleaned = filename.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127)
    for bad in ('"', ";", "\\"):
        cleaned = cleaned.replace(bad, "")
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        cleaned = "download"
    ascii_fallback = cleaned.encode("ascii", errors="ignore").decode("ascii").strip() or "download"
    disp = disposition if disposition in ("attachment", "inline") else "attachment"
    if ascii_fallback != cleaned:
        encoded = quote(cleaned, safe="")
        return f"{disp}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
    return f'{disp}; filename="{ascii_fallback}"'


def normalize_url_prefix(prefix: str) -> str:
    """Normalize a storage URL mount prefix to ``""`` or ``"/segment/..."``."""
    stripped = prefix.strip().strip("/")
    return f"/{stripped}" if stripped else ""


def split_storage_url(url: str) -> tuple[str, str]:
    """Split ``/files`` or ``https://example.com/files`` into a base URL and a route prefix."""
    parts = urlsplit(url.strip())
    base = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""
    return base, normalize_url_prefix(parts.path)


def build_storage_url(base_url: str, url_prefix: str, path: str) -> str:
    """Join base URL, route prefix, and normalized storage key with safe URL quoting."""
    norm = normalize_storage_path(path)
    prefix = normalize_url_prefix(url_prefix)
    base = base_url.rstrip("/")
    return f"{base}{prefix}/{quote(norm, safe='/')}"


def _canonical_payload(
    method: str,
    path: str,
    expires_ts: int,
    filename: str | None,
    content_type: str | None,
    *,
    url_prefix: str,
    disk_name: str,
) -> bytes:
    parts = [
        disk_name,
        method.upper(),
        normalize_url_prefix(url_prefix),
        path,
        str(expires_ts),
        "" if filename is None else filename,
        "" if content_type is None else content_type.strip().lower(),
    ]
    return json.dumps(parts, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _require_keys(encrypter: EncrypterProtocol | None) -> tuple[bytes, ...]:
    if encrypter is None:
        raise MissingKeyError("Storage signing requires an Encrypter.")
    keys = encrypter.sign_keys(domain=STORAGE_URL_DOMAIN)
    if not keys:
        raise MissingKeyError("No signing key available for storage URLs.")
    return keys


def sign_storage_request(
    *,
    method: str,
    path: str,
    expires_in: timedelta,
    encrypter: EncrypterProtocol | None,
    clock: Clock | None = None,
    url_prefix: str = "/storage",
    base_url: str = "",
    filename: str | None = None,
    content_type: str | None = None,
    disk_name: str = "",
) -> SignedRequest:
    """Create an HMAC-SHA256 signed GET or PUT storage request."""
    norm = normalize_storage_path(path)
    verb = method.upper()
    keys = _require_keys(encrypter)
    now_dt = clock.now() if clock is not None else date_now()
    expires_at = now_dt + expires_in
    expires_ts = int(expires_at.timestamp())

    normalized_ct = content_type.strip() if content_type is not None else None
    message = _canonical_payload(
        verb,
        norm,
        expires_ts,
        filename,
        normalized_ct,
        url_prefix=url_prefix,
        disk_name=disk_name,
    )
    sig = hmac.new(keys[0], message, hashlib.sha256).hexdigest()

    params: list[tuple[str, str]] = [("expires", str(expires_ts))]
    if filename is not None:
        params.append(("filename", filename))
    if normalized_ct is not None:
        params.append(("content_type", normalized_ct))
    params.append(("signature", sig))

    base = build_storage_url(base_url, url_prefix, norm)
    url = f"{base}?{urlencode(params)}"
    headers: dict[str, str] = {}
    if normalized_ct is not None:
        headers["Content-Type"] = normalized_ct
    return SignedRequest(method=verb, url=url, headers=headers, expires_at=expires_at)


def has_signature(raw_query: bytes) -> bool:
    """Return whether the query has a ``signature`` parameter, however it is spelled."""
    return any(
        unquote_to_bytes(chunk.partition(b"=")[0]).lower() == b"signature"
        for chunk in raw_query.split(b"&")
    )


def _extract_signed_params(raw_query: bytes) -> dict[bytes, bytes]:
    if not raw_query:
        raise InvalidSignatureError("Missing storage URL signature.")
    found: dict[bytes, bytes] = {}
    for chunk in raw_query.split(b"&"):
        if not chunk:
            continue
        key, sep, val = chunk.partition(b"=")
        decoded_key = unquote_to_bytes(key).lower()
        if decoded_key in _RESERVED_PARAMS:
            if key != decoded_key or not sep:
                raise InvalidSignatureError("Malformed signed storage query parameter.")
            if decoded_key in found:
                raise InvalidSignatureError("Duplicate signed storage query parameter.")
            found[decoded_key] = val
    return found


def _decode_param(raw_val: bytes, label: str) -> str:
    try:
        return unquote_plus(raw_val.decode("ascii"))
    except UnicodeDecodeError as exc:
        raise InvalidSignatureError(f"Invalid {label} parameter encoding.") from exc


def verify_storage_request(
    *,
    method: str,
    path: str,
    raw_query: str | bytes,
    encrypter: EncrypterProtocol | None,
    clock: Clock | None = None,
    url_prefix: str = "/storage",
    content_type: str | None = None,
    disk_name: str = "",
) -> VerifiedStorageSignature:
    """Strictly verify HMAC-SHA256 signature, expiry, method, and signed Content-Type."""
    norm = normalize_storage_path(path)
    verb = method.upper()
    query_bytes = raw_query.encode("utf-8") if isinstance(raw_query, str) else raw_query
    keys = _require_keys(encrypter)

    params = _extract_signed_params(query_bytes)
    if b"signature" not in params or b"expires" not in params:
        raise InvalidSignatureError("Missing signature or expires parameter.")

    try:
        provided_sig = params[b"signature"].decode("ascii")
        expires_text = params[b"expires"].decode("ascii")
    except UnicodeDecodeError as exc:
        raise InvalidSignatureError("Invalid signature or expires encoding.") from exc
    # Checked before the signature, and int() raises on very long input.
    if not expires_text.isdigit() or len(expires_text) > _MAX_EXPIRES_DIGITS:
        raise InvalidSignatureError("Invalid expires parameter.")
    expires_ts = int(expires_text)

    filename = _decode_param(params[b"filename"], "filename") if b"filename" in params else None
    signed_ct = (
        _decode_param(params[b"content_type"], "content_type")
        if b"content_type" in params
        else None
    )

    message = _canonical_payload(
        verb, norm, expires_ts, filename, signed_ct, url_prefix=url_prefix, disk_name=disk_name
    )
    matched = any(
        hmac.compare_digest(provided_sig, hmac.new(key, message, hashlib.sha256).hexdigest())
        for key in keys
    )
    if not matched:
        raise InvalidSignatureError("Invalid storage URL signature.")

    now_dt = clock.now() if clock is not None else date_now()
    if int(now_dt.timestamp()) >= expires_ts:
        raise ExpiredSignatureError("Storage URL signature has expired.")

    if signed_ct is not None:
        actual_ct = (content_type or "").strip().lower()
        if actual_ct != signed_ct.strip().lower():
            raise InvalidSignatureError("Signed Content-Type header mismatch.")

    return VerifiedStorageSignature(
        path=norm,
        method=verb,
        expires_at=datetime.fromtimestamp(expires_ts, tz=UTC),
        filename=filename,
        content_type=signed_ct,
    )
