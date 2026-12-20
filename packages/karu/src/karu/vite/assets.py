"""Safe static asset handler for Vite build outputs under public/build."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from karu.web import Request, Response
from karu.web.static import (
    _MIME_TYPES,
    _UNSANDBOXED_EXTS,
    public_asset_handler,
)

__all__ = ["_MIME_TYPES", "_UNSANDBOXED_EXTS", "build_asset_handler"]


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
    return public_asset_handler(
        build_root,
        allow_prefixes=None,
        block_dotfiles=False,
        cache_control="public, max-age=31536000, immutable",
    )
