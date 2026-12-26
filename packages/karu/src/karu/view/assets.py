"""Namespaced vendor asset registry with content-hash URLs and safe HTTP serving."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import quote

from karu.view.engine import validate_namespace
from karu.web.response import Response, text
from karu.web.static import resolve_static_file, static_file_response

__all__ = ["VendorAssets"]


class VendorAssets:
    """Per-instance registry of package static asset directories.

    A file that ``vendor:publish`` copied to ``<public_dir>/vendor/<ns>/`` replaces the package's.
    """

    def __init__(self, public_dir: str | Path | None = None) -> None:
        self.public_dir = Path(public_dir) if public_dir is not None else None
        self.published_dir = self.public_dir / "vendor" if self.public_dir is not None else None
        self._namespaces: dict[str, Path] = {}
        self._digests: dict[Path, tuple[int, int, str]] = {}

    def register(self, ns: str, path: str | Path) -> None:
        self._namespaces[validate_namespace(ns)] = Path(path)

    def namespaces(self) -> dict[str, Path]:
        return dict(self._namespaces)

    def resolve_file(self, ns: str, rel_path: str) -> Path | None:
        if ns not in self._namespaces:
            return None
        roots = [self._namespaces[ns]]
        if self.published_dir is not None:
            roots.insert(0, self.published_dir / ns)
        for root in roots:
            found = resolve_static_file(root, rel_path, block_dotfiles=False)
            if found is not None:
                return found
        return None

    def _digest(self, path: Path) -> str:
        stat = path.stat()
        cached = self._digests.get(path)
        if cached is not None and cached[:2] == (stat.st_mtime_ns, stat.st_size):
            return cached[2]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
        self._digests[path] = (stat.st_mtime_ns, stat.st_size, digest)
        return digest

    def asset_url(self, ns: str, rel_path: str) -> str:
        path = self.resolve_file(validate_namespace(ns), rel_path)
        if path is None:
            raise FileNotFoundError(f"Vendor asset not found: {ns}::{rel_path}")
        return f"/vendor/{ns}/{rel_path}?v={self._digest(path)}"

    def public_url(self, rel_path: str, prefix: str = "/static") -> str:
        """Return the address of a file in ``public/``, with a hash of its content.

        Browsers keep a file for a while, so only a new address brings them a change at once.
        ``prefix`` is where the app's ``public_asset_handler()`` route is. A file that isn't there
        gets its plain address: a page without it is better than no page.
        """
        rel_path = rel_path.lstrip("/")
        url = f"{prefix.rstrip('/')}/{quote(rel_path)}"
        if self.public_dir is None:
            return url
        found = resolve_static_file(self.public_dir, rel_path)
        return url if found is None else f"{url}?v={self._digest(found)}"

    def serve_response(self, ns: str, rel_path: str, *, version: str = "") -> Response:
        """Serve an asset, cached for good only when ``version`` is the hash of its content.

        Files that a stylesheet or script refers to by a relative URL come without a version, so
        browsers check those again and pick up a package upgrade.
        """
        path = self.resolve_file(ns, rel_path)
        if path is None:
            return text("Not Found", status=404)
        current = version == self._digest(path)
        return static_file_response(
            path,
            cache_control="public, max-age=31536000, immutable" if current else "no-cache",
        )
