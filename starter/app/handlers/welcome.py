"""Welcome, ping, static build asset, and fallback handlers for the Karu starter app."""

from __future__ import annotations

import mimetypes
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from karu import __version__, config, inertia
from karu.web import Request, Response, file, text
from karu.web import json as json_response

_BUILD_ROOT = Path(__file__).resolve().parent.parent.parent / "public" / "build"

_MIME_TYPES: Mapping[str, str] = MappingProxyType(
    {
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".json": "application/json",
        ".map": "application/json",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".avif": "image/avif",
        ".ico": "image/x-icon",
        ".svg": "image/svg+xml",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".otf": "font/otf",
    }
)

_UNSANDBOXED_EXTS: frozenset[str] = frozenset(
    {
        ".css",
        ".js",
        ".mjs",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
    }
)


def _safe_build_path(rel_path: str) -> Path | None:
    if (
        not rel_path
        or "\x00" in rel_path
        or "\r" in rel_path
        or "\n" in rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
    ):
        return None
    parts = rel_path.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        return None
    try:
        base = _BUILD_ROOT.resolve()
        candidate = (base / "/".join(parts)).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(base) or not candidate.is_file():
        return None
    return candidate


async def index(r: Request) -> Response:
    """Render the Karu Inertia v3 Welcome page."""
    cfg = config.current()
    return await inertia.render(
        "Welcome",
        {
            "app_name": cfg.app.name,
            "app_env": cfg.app.env,
            "version": __version__,
        },
        r=r,
    )


async def ping(r: Request) -> Response:
    """Return a minimal JSON heartbeat payload."""
    del r
    return json_response({"status": "ok", "framework": "karu"})


async def build_asset(r: Request) -> Response:
    """Serve built Vite assets from public/build with realpath containment."""
    target = _safe_build_path(r.path_value("path"))
    if target is None:
        return text("Not Found", status=404)
    ext = target.suffix.lower()
    media_type = _MIME_TYPES.get(ext) or mimetypes.guess_type(target.name)[0]
    if not media_type:
        media_type = "application/octet-stream"
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if ext not in _UNSANDBOXED_EXTS:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return file(target, media_type=media_type, headers=headers)


async def not_found(r: Request) -> Response:
    """Render JSON 404 for API requests and the Inertia Error page for web routes."""
    is_inertia = r.headers.get("x-inertia", "").lower() == "true"
    accept = r.headers.get("accept", "").lower()
    if r.path.startswith("/api/") or (not is_inertia and "application/json" in accept):
        return json_response({"message": "Not Found"}, status=404)
    return await inertia.render(
        "Error",
        {"status": 404, "message": "Page not found."},
        r=r,
        status=404,
    )
