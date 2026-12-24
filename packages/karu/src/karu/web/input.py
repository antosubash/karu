"""HTTP input parsing, content negotiation, cookie parsing, and lazy transforms."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from starlette.datastructures import QueryParams

type InputTransform = Callable[[str, Any], Any]

__all__ = [
    "InputTransform",
    "apply_transforms",
    "apply_transforms_to_mapping",
    "build_full_url_with_query",
    "expects_json_request",
    "extract_bearer_token",
    "format_full_url",
    "format_request_root",
    "media_type",
    "negotiate_media_type",
    "parse_accept",
    "parse_cookies",
    "wants_json_accept",
]


def expects_json_request(
    json_only: bool,
    x_requested_with: str,
    accept: str,
    *,
    is_inertia: bool = False,
) -> bool:
    """Return True for JSON-only routes, non-Inertia XHR, or JSON-preferring Accept headers."""
    return (
        json_only
        or (not is_inertia and x_requested_with.lower() == "xmlhttprequest")
        or wants_json_accept(accept)
    )


def format_request_root(is_secure: bool, host: str) -> str:
    """Format the scheme://host root URL for a request."""
    return f"{'https' if is_secure else 'http'}://{host}"


def format_full_url(root: str, path: str, query_string: str) -> str:
    """Format the full request URL including query string when non-empty."""
    return f"{root}{path}?{query_string}" if query_string else f"{root}{path}"


def extract_bearer_token(authorization: str) -> str | None:
    """Extract Bearer token from an Authorization header value."""
    scheme, _, token = authorization.partition(" ")
    return (token.strip() or None) if scheme.lower() == "bearer" else None


def wants_json_accept(accept: str) -> bool:
    """Return True when an HTTP Accept header expresses JSON preference."""
    if not accept:
        return False
    if negotiate_media_type(accept, ("application/json", "text/html")) == "application/json":
        return True
    lowered = accept.lower()
    return "+json" in lowered or "application/json" in lowered


def apply_transforms(
    value: Any,
    transforms: Sequence[InputTransform],
    prefix: str = "",
) -> Any:
    """Recursively apply registered (dot_path, value) transforms to JSON-like structures."""
    if not transforms:
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            path = f"{prefix}.{key}" if prefix else key
            out[key] = apply_transforms(v, transforms, path)
        return out
    if isinstance(value, list):
        return [
            apply_transforms(item, transforms, f"{prefix}.{idx}" if prefix else str(idx))
            for idx, item in enumerate(value)
        ]
    current = value
    for fn in transforms:
        current = fn(prefix, current)
    return current


def apply_transforms_to_mapping(
    data: Mapping[str, Any],
    transforms: Sequence[InputTransform],
) -> dict[str, Any]:
    """Apply transforms to a top-level mapping."""
    if not transforms:
        return dict(data)
    result: dict[str, Any] = {}
    for k, v in data.items():
        key = str(k)
        result[key] = apply_transforms(v, transforms, key)
    return result


def parse_cookies(header_values: Sequence[str]) -> dict[str, str]:
    """Parse one or more Cookie request headers without failing on malformed pairs."""
    cookies: dict[str, str] = {}
    for raw in header_values:
        for chunk in raw.split(";"):
            if "=" not in chunk:
                continue
            name, val = chunk.split("=", 1)
            key = name.strip()
            if not key:
                continue
            cleaned = val.strip()
            if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
                cleaned = cleaned[1:-1]
            cookies[key] = cleaned
    return cookies


def parse_accept(header: str) -> list[tuple[str, float]]:
    """Parse an HTTP Accept header into (media_range, q_weight) tuples sorted by preference."""
    items: list[tuple[str, float, int]] = []
    for raw_range in header.split(","):
        part = raw_range.strip()
        if not part:
            continue
        segments = [s.strip() for s in part.split(";")]
        media = segments[0].lower()
        if not media or "/" not in media:
            continue
        q = 1.0
        extra_params = 0
        for param in segments[1:]:
            if "=" not in param:
                continue
            k, v = param.split("=", 1)
            if k.strip().lower() == "q":
                try:
                    q = float(v.strip())
                except ValueError:
                    q = 0.0
            else:
                extra_params += 1
        q = max(0.0, min(1.0, q))
        if q <= 0.0:
            continue
        type_part, subtype_part = media.split("/", 1)
        specificity = (
            (0 if type_part == "*" else 2) + (0 if subtype_part == "*" else 1) + extra_params
        )
        items.append((media, q, specificity))
    items.sort(key=lambda entry: (entry[1], entry[2]), reverse=True)
    return [(media, q) for media, q, _ in items]


def _normalize_media_type(candidate: str) -> str:
    lowered = candidate.strip().lower()
    if lowered == "json":
        return "application/json"
    if lowered == "html":
        return "text/html"
    if lowered == "text":
        return "text/plain"
    if lowered == "xml":
        return "application/xml"
    return lowered


def _media_match_score(accepted: str, candidate: str) -> int:
    if accepted == candidate:
        return 3
    if "/" not in accepted or "/" not in candidate:
        return 0
    a_type, a_sub = accepted.split("/", 1)
    c_type, c_sub = candidate.split("/", 1)
    if a_type == "*" and a_sub == "*":
        return 1
    if a_type == c_type and a_sub == "*":
        return 2
    if a_type == c_type and a_sub == c_sub:
        return 3
    return 0


def negotiate_media_type(header: str, candidates: Sequence[str]) -> str | None:
    """Return the preferred candidate media type matching Accept header, or None."""
    if not candidates:
        return None
    if not header.strip():
        return candidates[0]
    parsed = parse_accept(header)
    if not parsed:
        return None
    best_candidate: str | None = None
    best_rank: tuple[float, int, int] = (-1.0, -1, -1)
    total = len(candidates)
    for idx, raw_cand in enumerate(candidates):
        cand = _normalize_media_type(raw_cand)
        for media_range, q in parsed:
            score = _media_match_score(media_range, cand)
            if score == 0:
                continue
            rank = (q, score, total - idx)
            if rank > best_rank:
                best_rank = rank
                best_candidate = raw_cand
    return best_candidate


def build_full_url_with_query(
    full_url: str,
    existing: QueryParams,
    overrides: Mapping[str, Any],
) -> str:
    """Merge query parameter overrides onto full_url (None removes a key)."""
    parts = urlsplit(full_url)
    merged: list[tuple[str, str]] = []
    override_keys = set(overrides.keys())
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k not in override_keys:
            merged.append((k, v))
    if not parts.query and existing:
        for k, v in existing.multi_items():
            if k not in override_keys:
                merged.append((k, v))
    for k, v in overrides.items():
        if v is None:
            continue
        if isinstance(v, (list, tuple)):
            for item in v:
                merged.append((k, str(item)))
        else:
            merged.append((k, str(v)))
    query = urlencode(merged)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


def media_type(headers: Mapping[str, str]) -> str:
    """The media type in ``Content-Type``, in lower case and without its parameters."""
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()
