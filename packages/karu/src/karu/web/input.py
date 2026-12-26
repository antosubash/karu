"""HTTP input parsing, content negotiation, cookie parsing, and lazy transforms."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from starlette.datastructures import QueryParams

from karu._internal.quality import split_quality

type InputTransform = Callable[[str, Any], Any]

__all__ = [
    "InputTransform",
    "apply_transforms",
    "build_full_url_with_query",
    "changes_edges_only",
    "expects_json_request",
    "extract_bearer_token",
    "format_full_url",
    "format_request_root",
    "is_json_media_type",
    "media_type",
    "negotiate_media_type",
    "parse_accept",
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


def is_json_media_type(value: str) -> bool:
    """Return True for ``application/json`` and structured ``+json`` media types."""
    return value == "application/json" or value.endswith("+json")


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


def changes_edges_only[F: Callable[..., Any]](transform: F) -> F:
    """Mark a transform that changes nothing but empty strings and outer whitespace.

    ``apply_transforms()`` then skips every other value, when all transforms are such.
    """
    setattr(transform, "karu_edges_only", True)  # noqa: B010 - functions declare no attributes
    return transform


def apply_transforms(
    value: Any,
    transforms: Sequence[InputTransform],
    prefix: str = "",
) -> Any:
    """Recursively apply registered (dot_path, value) transforms to JSON-like structures."""
    if not transforms:
        return value
    edges_only = all(getattr(fn, "karu_edges_only", False) for fn in transforms)
    return _apply(value, transforms, prefix, edges_only)


def _keeps(value: Any) -> bool:
    """Whether a transform that only changes empty strings and outer whitespace leaves ``value``."""
    kind = type(value)
    if kind is str:
        return value != "" and not value[0].isspace() and not value[-1].isspace()
    return kind is int or kind is bool or kind is float or value is None


def _apply(value: Any, transforms: Sequence[InputTransform], path: str, edges_only: bool) -> Any:
    # A large body has many values, so those that stay as they are get no call and no path.
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if edges_only and _keeps(v):
                out[key] = v
            else:
                out[key] = _apply(v, transforms, f"{path}.{key}" if path else key, edges_only)
        return out
    if isinstance(value, list):
        return [
            item
            if edges_only and _keeps(item)
            else _apply(item, transforms, f"{path}.{idx}" if path else str(idx), edges_only)
            for idx, item in enumerate(value)
        ]
    for fn in transforms:
        value = fn(path, value)
    return value


def parse_accept(header: str) -> list[tuple[str, float]]:
    """Parse an HTTP Accept header into (media_range, q_weight) tuples sorted by preference."""
    items: list[tuple[str, float, int]] = []
    for raw_range in header.split(","):
        value, q, extra_params = split_quality(raw_range)
        media = value.lower()
        if "/" not in media or q <= 0.0:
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
