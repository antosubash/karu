"""Pure-stdlib AWS Signature Version 4 request signer (reusable by SES, SQS, etc.)."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote, urlsplit

from karu import date as karu_date
from karu._internal.json import SecretStr
from karu._internal.outbound import unwrap_secret

__all__ = ["sign_aws_v4", "validate_aws_region"]

_AWS_REGION_RE = re.compile(r"^[a-z0-9-]+$")
_ALGORITHM = "AWS4-HMAC-SHA256"
_RESERVED_HEADERS = frozenset(
    {
        "authorization",
        "host",
        "x-amz-date",
        "x-amz-content-sha256",
        "x-amz-security-token",
    }
)


def validate_aws_region(region: str, *, label: str = "AWS") -> str:
    """Strip and validate an AWS region identifier (e.g. ``us-east-1``)."""
    cleaned = region.strip()
    if not cleaned or not _AWS_REGION_RE.fullmatch(cleaned):
        raise ValueError(f"{label} requires a valid AWS region (got {region!r}).")
    return cleaned


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _canonical_uri(path: str) -> str:
    if not path:
        return "/"
    encoded = quote(path, safe="/-_.~")
    return encoded if encoded.startswith("/") else f"/{encoded}"


def _canonical_query(query: str) -> str:
    if not query:
        return ""
    pairs = parse_qsl(query, keep_blank_values=True)
    encoded_pairs = sorted((quote(k, safe="-_.~"), quote(v, safe="-_.~")) for k, v in pairs)
    return "&".join(f"{k}={v}" for k, v in encoded_pairs)


def _canonical_host(scheme: str, netloc: str) -> str:
    host = netloc.strip().lower()
    if scheme == "https" and host.endswith(":443"):
        return host[:-4]
    if scheme == "http" and host.endswith(":80"):
        return host[:-3]
    return host


def _normalize_header_value(value: str) -> str:
    return " ".join(value.strip().split())


def sign_aws_v4(
    method: str,
    url: str,
    *,
    service: str,
    region: str,
    access_key_id: str,
    secret_access_key: str | SecretStr,
    session_token: str | SecretStr | None = None,
    headers: Mapping[str, str] | None = None,
    body: bytes | str = b"",
    now: datetime | None = None,
) -> dict[str, str]:
    """Return request headers signed with AWS Signature Version 4.

    Produces ``Authorization``, ``x-amz-date``, ``x-amz-content-sha256``, and
    (when ``session_token`` is set) ``x-amz-security-token`` merged with any
    caller-provided headers.
    """
    http_method = method.strip().upper()
    if not http_method:
        raise ValueError("AWS SigV4 signing requires a non-empty HTTP method.")
    parsed = urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"AWS SigV4 signing requires an absolute URL (got {url!r}).")
    svc = service.strip()
    reg = region.strip()
    key_id = access_key_id.strip()
    secret = unwrap_secret(secret_access_key).strip()
    token = unwrap_secret(session_token).strip()
    if not svc or not reg:
        raise ValueError("AWS SigV4 signing requires non-empty service and region.")
    if not key_id or not secret:
        raise ValueError(
            "AWS SigV4 signing requires non-empty access_key_id and secret_access_key."
        )

    dt = (now if now is not None else karu_date.now()).astimezone(UTC)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")

    payload = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    payload_hash = hashlib.sha256(payload).hexdigest()

    host = _canonical_host(parsed.scheme.lower(), parsed.netloc)

    out_headers: dict[str, str] = {}
    out_header_keys: dict[str, str] = {}
    canonical_map: dict[str, str] = {}
    if headers:
        for name, val in headers.items():
            lower = name.strip().lower()
            if not lower or lower in _RESERVED_HEADERS:
                continue
            prev_key = out_header_keys.get(lower)
            if prev_key is not None and prev_key != name:
                out_headers.pop(prev_key, None)
            out_headers[name] = val
            out_header_keys[lower] = name
            canonical_map[lower] = _normalize_header_value(val)

    canonical_map["host"] = host
    canonical_map["x-amz-content-sha256"] = payload_hash
    canonical_map["x-amz-date"] = amz_date
    out_headers["x-amz-content-sha256"] = payload_hash
    out_headers["x-amz-date"] = amz_date
    if token:
        canonical_map["x-amz-security-token"] = _normalize_header_value(token)
        out_headers["x-amz-security-token"] = token

    sorted_header_names = sorted(canonical_map)
    canonical_headers = "".join(f"{name}:{canonical_map[name]}\n" for name in sorted_header_names)
    signed_headers = ";".join(sorted_header_names)

    canonical_request = "\n".join(
        (
            http_method,
            _canonical_uri(parsed.path),
            _canonical_query(parsed.query),
            canonical_headers,
            signed_headers,
            payload_hash,
        )
    )
    canonical_request_hash = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()

    credential_scope = f"{date_stamp}/{reg}/{svc}/aws4_request"
    string_to_sign = "\n".join(
        (
            _ALGORITHM,
            amz_date,
            credential_scope,
            canonical_request_hash,
        )
    )

    k_date = _hmac_sha256(f"AWS4{secret}".encode(), date_stamp)
    k_region = _hmac_sha256(k_date, reg)
    k_service = _hmac_sha256(k_region, svc)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out_headers["Authorization"] = (
        f"{_ALGORITHM} Credential={key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out_headers
