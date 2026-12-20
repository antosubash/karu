"""Safe static asset serving helpers for plain public/ directories and Vite builds."""

from __future__ import annotations

import mimetypes
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

from karu.web.request import Request
from karu.web.response import Response, file, text

__all__ = ["public_asset_handler"]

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

_DEFAULT_ALLOW_PREFIXES: tuple[str, ...] = ("css/", "js/", "images/", "fonts/")


def _normalize_prefixes(allow_prefixes: Sequence[str] | None) -> tuple[str, ...] | None:
    if allow_prefixes is None:
        return None
    normalized: list[str] = []
    for raw in allow_prefixes:
        clean = raw.strip().lstrip("/")
        if clean:
            normalized.append(clean if clean.endswith("/") else f"{clean}/")
    return tuple(normalized)


def _safe_static_path(
    root: Path,
    rel_path: str,
    *,
    allow_prefixes: tuple[str, ...] | None = None,
    block_dotfiles: bool = True,
) -> Path | None:
    """Resolve rel_path strictly inside root, blocking traversal, dotfiles, and symlink escapes."""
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
    if block_dotfiles and any(part.startswith(".") for part in parts):
        return None
    clean_rel = "/".join(parts)
    if allow_prefixes is not None and not any(clean_rel.startswith(p) for p in allow_prefixes):
        return None
    try:
        base = root.resolve()
        candidate = (base / clean_rel).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(base) or not candidate.is_file():
        return None
    if block_dotfiles:
        rel_resolved = candidate.relative_to(base).parts
        if any(part.startswith(".") for part in rel_resolved):
            return None
    return candidate


def _serve_static_file(target: Path, *, cache_control: str) -> Response:
    ext = target.suffix.lower()
    media_type = (
        _MIME_TYPES.get(ext) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    )
    headers = {
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
    }
    if ext not in _UNSANDBOXED_EXTS:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    return file(target, media_type=media_type, headers=headers)


def public_asset_handler(
    public_path: str | Path = "public",
    *,
    allow_prefixes: Sequence[str] | None = _DEFAULT_ALLOW_PREFIXES,
    cache_control: str = "public, max-age=3600",
    path_param: str = "path",
    block_dotfiles: bool = True,
) -> Callable[[Request], Awaitable[Response]]:
    """Return a route handler serving static assets from a plain public/ directory safely.

    Rejects path traversal, NUL/CR/LF, backslashes, absolute paths, dotfiles
    (including symlink targets resolving to dotfiles), symlinks escaping
    ``public_path``, and paths outside ``allow_prefixes``. Serves matched files
    with ``X-Content-Type-Options: nosniff``, configurable ``Cache-Control``,
    and sandbox CSP for active types such as SVG/HTML/JSON.
    """
    root = Path(public_path)
    prefixes = _normalize_prefixes(allow_prefixes)

    async def _serve_public_asset(r: Request) -> Response:
        target = _safe_static_path(
            root,
            r.path_value(path_param),
            allow_prefixes=prefixes,
            block_dotfiles=block_dotfiles,
        )
        if target is None:
            return text("Not Found", status=404)
        return _serve_static_file(target, cache_control=cache_control)

    return _serve_public_asset
