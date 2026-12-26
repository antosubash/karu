"""Public HTML and feed caching (via ``karu.cache``) with weak ETag / 304 support."""

from __future__ import annotations

from typing import Any

from karu import require_app, services_of
from karu.web import Request, Response
from karu_pages.caching import (
    apply_public_cache_headers,
    compute_etag,
    matches_etag,
    not_modified_response,
)
from karu_pages.caching import current_generation as current_pages_generation

from karu_content.settings import Settings

__all__ = [
    "apply_public_cache_headers",
    "bump_content_cache_generation",
    "cached_or_not_modified",
    "compute_etag",
    "current_generation",
    "get_cached_payload",
    "matches_etag",
    "not_modified_response",
    "put_cached_payload",
]

_GEN_KEY = "karu_content:gen"


type Generation = tuple[int, int]


def _cache_key(generation: Generation, key: str) -> str:
    content, pages = generation
    return f"karu_content:v{content}.{pages}:{key}"


async def current_generation() -> Generation:
    """Return the invalidation counters of ``karu-content`` and ``karu-pages``.

    Entries show synced sections, which are saved in ``karu-pages``.
    """
    app = require_app("karu_content")
    raw = await app.cache.get(_GEN_KEY)
    own = int(raw) if isinstance(raw, int) and raw >= 0 else 0
    return own, await current_pages_generation()


async def bump_content_cache_generation() -> None:
    """Atomically invalidate all cached public pages and feeds in O(1)."""
    app = require_app("karu_content")
    await app.cache.increment(_GEN_KEY, 1)


async def get_cached_payload(key: str) -> dict[str, Any] | None:
    """Return cached ``{"body": ..., "etag": ..., "content_type": ...}`` when present."""
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return None
    app = require_app("karu_content")
    gen = await current_generation()
    cached = await app.cache.get(_cache_key(gen, key))
    return cached if isinstance(cached, dict) else None


async def put_cached_payload(key: str, payload: dict[str, Any], *, generation: Generation) -> None:
    """Store rendered body + ETag in ``app.cache`` when caching is enabled.

    ``generation`` is the one from before the content was read: if that changed since, nobody
    looks for this copy.
    """
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return
    app = require_app("karu_content")
    await app.cache.put(_cache_key(generation, key), payload, ttl=ttl)


async def cached_or_not_modified(request: Request, key: str) -> Response | None:
    """Return a cached 200 or 304 response if ``key`` is warm in ``app.cache``, else ``None``."""
    cached = await get_cached_payload(key)
    if cached is None:
        return None
    ttl = services_of(Settings).cache_ttl
    etag = str(cached["etag"])
    last_modified = cached.get("last_modified")
    if matches_etag(request, etag):
        return not_modified_response(etag=etag, cache_ttl=ttl, last_modified=last_modified)
    body_str = str(cached["body"])
    content_type = str(cached.get("content_type") or "text/html; charset=utf-8")
    resp = Response(body=body_str.encode("utf-8"), status=200).with_header(
        "content-type", content_type
    )
    return apply_public_cache_headers(resp, etag=etag, cache_ttl=ttl, last_modified=last_modified)
