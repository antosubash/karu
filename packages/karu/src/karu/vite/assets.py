"""Safe static asset handler for Vite build outputs under public/build."""

from __future__ import annotations

import mimetypes
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from types import MappingProxyType

from karu.web import Request, Response, file, text

__all__ = ["build_asset_handler"]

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


def _safe_build_path(build_root: Path, rel_path: str) -> Path | None:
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
        base = build_root.resolve()
        candidate = (base / "/".join(parts)).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(base) or not candidate.is_file():
        return None
    return candidate


def build_asset_handler(
    public_path: str | Path = "public",
    *,
    build_dir: str = "build",
) -> Callable[[Request], Awaitable[Response]]:
    """Return a route handler serving built Vite assets from public/build safely.

    Rejects path traversal, NUL/CR/LF, backslashes, absolute paths, and symlinks
    escaping the build directory. Serves matched files with immutable caching
    and ``X-Content-Type-Options: nosniff`` (plus sandbox CSP for active types
    such as SVG/HTML/JSON).
    """
    clean_dir = build_dir.strip("/")
    root = Path(public_path)
    build_root = root / clean_dir if clean_dir else root

    async def _serve_build_asset(r: Request) -> Response:
        target = _safe_build_path(build_root, r.path_value("path"))
        if target is None:
            return text("Not Found", status=404)
        ext = target.suffix.lower()
        media_type = (
            _MIME_TYPES.get(ext)
            or mimetypes.guess_type(target.name)[0]
            or "application/octet-stream"
        )
        headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if ext not in _UNSANDBOXED_EXTS:
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return file(target, media_type=media_type, headers=headers)

    return _serve_build_asset
