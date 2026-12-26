"""Public page HTML caching (via ``karu.cache``) and weak ETag / 304 helpers."""

from __future__ import annotations

import hashlib
from typing import Any

from karu import require_app, services_of
from karu.web import Request, Response

from karu_pages.settings import Settings

_GEN_KEY = "karu_pages:gen"
_SITEMAP_GEN_KEY = "karu_pages:sitemap_gen"


def _page_cache_key(generation: int, locale: str, slug: str) -> str:
    return f"karu_pages:v{generation}:page:{locale}:{slug}"


def _sitemap_cache_key(page_gen: int, sitemap_gen: int, origin: str) -> str:
    digest = hashlib.sha256(origin.encode("utf-8")).hexdigest()[:16]
    return f"karu_pages:v{page_gen}:s{sitemap_gen}:sitemap:{digest}"


async def current_generation() -> int:
    """Return the monotonic invalidation generation counter for public page cache."""
    app = require_app("karu_pages")
    raw = await app.cache.get(_GEN_KEY)
    return int(raw) if isinstance(raw, int) and raw >= 0 else 0


async def _current_sitemap_generation() -> int:
    app = require_app("karu_pages")
    raw = await app.cache.get(_SITEMAP_GEN_KEY)
    return int(raw) if isinstance(raw, int) and raw >= 0 else 0


async def bump_page_cache_generation() -> None:
    """Atomically invalidate cached public pages only (leaving shared chrome caches warm)."""
    app = require_app("karu_pages")
    await app.cache.increment(_GEN_KEY, 1)


async def bump_cache_generation() -> None:
    """Atomically invalidate cached public pages and shared chrome caches in O(1)."""
    from karu_pages.chrome_cache import bump_chrome_cache_generation

    await bump_chrome_cache_generation()


async def forget_page_cache(slug: str, locale: str) -> None:
    """Invalidate one cached public page (and fallback-locale entries when default locale)."""
    settings = services_of(Settings)
    if locale == settings.default_locale:
        # Other locales can cache fallback renders of default_locale pages; bump page generation
        # so no fallback locale entry can serve stale/unpublished/deleted content.
        await bump_page_cache_generation()
        return
    app = require_app("karu_pages")
    gen = await current_generation()
    await app.cache.forget(_page_cache_key(gen, locale, slug))
    await app.cache.forget(_page_cache_key(gen, locale, "__homepage__"))
    await app.cache.increment(_SITEMAP_GEN_KEY, 1)


async def get_cached_page(slug: str, locale: str) -> dict[str, Any] | None:
    """Return cached ``{"html": ..., "etag": ..., "last_modified": ...}`` if enabled and present."""
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return None
    app = require_app("karu_pages")
    gen = await current_generation()
    cached = await app.cache.get(_page_cache_key(gen, locale, slug))
    return cached if isinstance(cached, dict) else None


async def put_cached_page(slug: str, locale: str, payload: dict[str, Any]) -> None:
    """Store rendered public page HTML + ETag in ``app.cache`` when caching is enabled."""
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return
    app = require_app("karu_pages")
    gen = await current_generation()
    await app.cache.put(_page_cache_key(gen, locale, slug), payload, ttl=ttl)


async def get_cached_sitemap(origin: str) -> str | None:
    """Return cached sitemap XML for ``origin`` if caching is enabled and present."""
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return None
    app = require_app("karu_pages")
    page_gen = await current_generation()
    sitemap_gen = await _current_sitemap_generation()
    cached = await app.cache.get(_sitemap_cache_key(page_gen, sitemap_gen, origin))
    return cached if isinstance(cached, str) else None


async def put_cached_sitemap(origin: str, body: str) -> None:
    """Store rendered sitemap XML for ``origin`` when caching is enabled."""
    ttl = services_of(Settings).cache_ttl
    if ttl <= 0:
        return
    app = require_app("karu_pages")
    page_gen = await current_generation()
    sitemap_gen = await _current_sitemap_generation()
    await app.cache.put(_sitemap_cache_key(page_gen, sitemap_gen, origin), body, ttl=ttl)


def compute_etag(html: str) -> str:
    """Compute a weak ETag digest from rendered HTML."""
    digest = hashlib.sha256(html.encode("utf-8")).hexdigest()[:24]
    return f'W/"{digest}"'


def matches_etag(request: Request | None, etag: str) -> bool:
    """Return whether ``request`` carries an ``If-None-Match`` matching ``etag``."""
    if request is None:
        return False
    header = request.headers.get("if-none-match")
    if not header:
        return False
    target = etag.removeprefix("W/")
    for token in header.split(","):
        cleaned = token.strip()
        if cleaned == "*" or cleaned == etag or cleaned.removeprefix("W/") == target:
            return True
    return False


def apply_public_cache_headers(
    response: Response,
    *,
    etag: str,
    cache_ttl: int,
    last_modified: str | None = None,
) -> Response:
    """Attach ETag, optional Last-Modified, and Cache-Control headers to a public response."""
    response.headers["ETag"] = etag
    if last_modified:
        response.headers["Last-Modified"] = last_modified
    if cache_ttl > 0:
        response.headers["Cache-Control"] = f"public, max-age={min(cache_ttl, 60)}, must-revalidate"
    else:
        response.headers["Cache-Control"] = "public, no-cache"
    return response


def not_modified_response(
    *, etag: str, cache_ttl: int, last_modified: str | None = None
) -> Response:
    """Build a ``304 Not Modified`` response carrying matching validators."""
    resp = Response(body=b"", status=304)
    return apply_public_cache_headers(
        resp, etag=etag, cache_ttl=cache_ttl, last_modified=last_modified
    )
