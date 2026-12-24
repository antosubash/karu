"""Safe static asset serving helpers for plain public/ directories and Vite builds."""

from __future__ import annotations

import mimetypes
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from karu.web._mime import SANDBOX_CSP, STATIC_MIME_TYPES, UNSANDBOXED_STATIC_EXTS
from karu.web.request import Request
from karu.web.response import Response, file, text

__all__ = ["public_asset_handler", "resolve_static_file", "static_file_response"]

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


def _mount_dir(pattern: str) -> str | None:
    """``"/assets/js/{path:path}"`` -> ``"js/"``: the literal directory the route is mounted at."""
    literal = pattern.split("{", 1)[0].strip("/")
    if not literal:
        return None
    return f"{literal.rsplit('/', 1)[-1]}/"


def resolve_static_file(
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


def static_file_response(target: Path, *, cache_control: str) -> Response:
    """Serve a static file with its media type, sandboxing types that can run scripts."""
    ext = target.suffix.lower()
    media_type = (
        STATIC_MIME_TYPES.get(ext)
        or mimetypes.guess_type(target.name)[0]
        or "application/octet-stream"
    )
    headers = {
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
    }
    if ext not in UNSANDBOXED_STATIC_EXTS:
        headers["Content-Security-Policy"] = SANDBOX_CSP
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

    The captured path is resolved from ``public_path``: on ``"/static/{path:path}"`` a request
    for ``/static/js/app.js`` serves ``public/js/app.js``. When the route itself is mounted at
    an allowed directory (``"/js/{path:path}"``), the captured path is relative to it, so
    ``/js/app.js`` serves ``public/js/app.js``. 404s carry ``X-Karu-Reason``
    ``asset-prefix-not-allowed`` or ``asset-not-found`` in debug/testing.
    """
    root = Path(public_path)
    prefixes = _normalize_prefixes(allow_prefixes)

    async def _serve_public_asset(request: Request) -> Response:
        rel = request.path_value(path_param)
        if prefixes is not None and not rel.startswith(prefixes):
            mount = _mount_dir(request.route_pattern)
            if mount is None or mount not in prefixes:
                request.set_reason("asset-prefix-not-allowed")
                return text("Not Found", status=404)
            rel = f"{mount}{rel}"  # "/js/{path:path}" serves public/js/<path>
        target = resolve_static_file(
            root, rel, allow_prefixes=prefixes, block_dotfiles=block_dotfiles
        )
        if target is None:
            request.set_reason("asset-not-found")
            return text("Not Found", status=404)
        request.same_for_everyone()
        return static_file_response(target, cache_control=cache_control)

    return _serve_public_asset
