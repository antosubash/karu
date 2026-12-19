"""Namespaced vendor asset registry with content-hash URLs and safe HTTP serving."""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from karu.view.engine import validate_namespace
from karu.web.response import Response, file, text

__all__ = ["VendorAssets"]

_EXPLICIT_MIME_TYPES: Mapping[str, str] = MappingProxyType(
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
        ".eot": "application/vnd.ms-fontobject",
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".xml": "application/xml",
    }
)

_UNSANDBOXED_EXTENSIONS: frozenset[str] = frozenset(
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
        ".eot",
    }
)

_DANGEROUS_MIME_PREFIXES: tuple[str, ...] = (
    "text/html",
    "image/svg+xml",
    "application/xml",
    "text/xml",
    "application/xhtml+xml",
)


def _validate_rel_path(rel_path: str) -> str:
    if (
        not isinstance(rel_path, str)
        or not rel_path
        or "\x00" in rel_path
        or "\r" in rel_path
        or "\n" in rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
    ):
        raise ValueError(f"Invalid vendor asset path: {rel_path!r}.")
    parts = rel_path.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        raise ValueError(f"Invalid vendor asset path: {rel_path!r}.")
    return "/".join(parts)


def _guess_media_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _EXPLICIT_MIME_TYPES:
        return _EXPLICIT_MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed if guessed else "application/octet-stream"


def _requires_sandbox(path: Path, media_type: str) -> bool:
    ext = path.suffix.lower()
    if ext not in _UNSANDBOXED_EXTENSIONS:
        return True
    mime_base = media_type.split(";", maxsplit=1)[0].strip().lower()
    return mime_base.startswith(_DANGEROUS_MIME_PREFIXES)


class VendorAssets:
    """Per-instance registry of package static asset directories."""

    def __init__(self) -> None:
        self._namespaces: dict[str, Path] = {}
        self._hash_cache: dict[tuple[str, str], tuple[int, int, str]] = {}

    def register(self, ns: str, path: str | Path) -> None:
        valid_ns = validate_namespace(ns)
        self._namespaces[valid_ns] = Path(path)

    def namespaces(self) -> dict[str, Path]:
        return dict(self._namespaces)

    def resolve_file(self, ns: str, rel_path: str) -> Path | None:
        try:
            valid_ns = validate_namespace(ns)
            clean_rel = _validate_rel_path(rel_path)
        except ValueError:
            return None
        base = self._namespaces.get(valid_ns)
        if base is None or not base.is_dir():
            return None
        try:
            resolved_base = base.resolve()
            resolved = (base / clean_rel).resolve()
        except (OSError, ValueError):
            return None
        if not resolved.is_relative_to(resolved_base) or not resolved.is_file():
            return None
        return resolved

    def asset_url(self, ns: str, rel_path: str) -> str:
        valid_ns = validate_namespace(ns)
        clean_rel = _validate_rel_path(rel_path)
        path = self.resolve_file(valid_ns, clean_rel)
        if path is None:
            raise FileNotFoundError(f"Vendor asset not found: {valid_ns}::{clean_rel}")
        stat = path.stat()
        cache_key = (valid_ns, clean_rel)
        cached = self._hash_cache.get(cache_key)
        if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
            digest = cached[2]
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
            self._hash_cache[cache_key] = (stat.st_mtime_ns, stat.st_size, digest)
        return f"/vendor/{valid_ns}/{clean_rel}?v={digest}"

    def serve_response(self, ns: str, rel_path: str) -> Response:
        path = self.resolve_file(ns, rel_path)
        if path is None:
            return text("Not Found", status=404)
        media_type = _guess_media_type(path)
        headers: dict[str, str] = {
            "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if _requires_sandbox(path, media_type):
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
        return file(path, media_type=media_type, headers=headers)
