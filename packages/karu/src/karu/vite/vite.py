"""Per-instance Vite manifest (reloaded when the file changes) and local-only HMR tag builder."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from markupsafe import Markup, escape

from karu._internal.json import decode_json

__all__ = ["Vite"]

_BAD_HOT_CHARS_RE = re.compile(r"[\s\x00-\x1f\x7f<>\"']")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_ALLOWED_HOT_SCHEMES = frozenset({"http", "https"})


def _validate_asset_path(rel: str) -> str:
    """Validate a relative Vite entrypoint or manifest asset path."""
    if (
        not isinstance(rel, str)
        or not rel
        or _CTRL_CHARS_RE.search(rel) is not None
        or "\\" in rel
        or rel.startswith("/")
    ):
        raise ValueError(f"Invalid Vite asset path: {rel!r}.")
    head_part = re.split(r"[/?#]", rel, maxsplit=1)[0]
    if ":" in head_part:
        raise ValueError(f"Invalid Vite asset path (scheme disallowed): {rel!r}.")
    parts = rel.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        raise ValueError(f"Invalid Vite asset path: {rel!r}.")
    return "/".join(parts)


def _validate_asset_url(raw: str) -> str:
    """Validate optional ASSET_URL base (empty or http(s) URL without query/fragment)."""
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return ""
    if _BAD_HOT_CHARS_RE.search(cleaned) is not None:
        raise ValueError(f"Invalid ASSET_URL: {raw!r}.")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme.lower() not in _ALLOWED_HOT_SCHEMES
        or not parsed.netloc
        or "?" in cleaned
        or "#" in cleaned
    ):
        raise ValueError(f"ASSET_URL must be an http(s) URL without query/fragment, got {raw!r}.")
    return cleaned


@dataclass(frozen=True, slots=True)
class _Manifest:
    entries: dict[str, Any]
    version: str
    stamp: tuple[int, int]  # (mtime, size) of the file it was read from


class Vite:
    """Render Vite script/style tags with strict local-only HMR and CSP nonce support."""

    def __init__(
        self,
        public_dir: str | Path,
        *,
        build_dir: str = "build",
        manifest_name: str = "manifest.json",
        hot_file: str = "hot",
        app_env: str = "production",
        nonce_fn: Callable[[], str | None] | None = None,
        asset_url: str = "",
    ) -> None:
        self._public_dir = Path(public_dir)
        self._build_dir = build_dir.strip("/")
        self._manifest_name = manifest_name
        self._hot_file = hot_file
        self._app_env = app_env
        self._nonce_fn = nonce_fn
        self._asset_base = _validate_asset_url(asset_url)
        self._loaded: _Manifest | None = None

    def is_hmr(self) -> bool:
        """Return True ONLY when app_env == 'local' and public/hot exists as a regular file."""
        if self._app_env != "local":
            return False
        hot_path = self._public_dir / self._hot_file
        return hot_path.is_file()

    def _read_hot_url(self) -> str:
        if self._app_env != "local":
            raise RuntimeError("Vite HMR hot file cannot be read outside APP_ENV='local'.")
        hot_path = self._public_dir / self._hot_file
        raw = hot_path.read_text(encoding="utf-8").strip()
        if not raw or _BAD_HOT_CHARS_RE.search(raw) is not None:
            raise ValueError(f"Invalid Vite hot URL: {raw!r}.")
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in _ALLOWED_HOT_SCHEMES or not parsed.netloc:
            raise ValueError(f"Invalid Vite hot URL scheme or host: {raw!r}.")
        if not parsed.path and self._build_dir:
            # A bare origin (older hot-file plugins) means "the dev server's base", which Karu's
            # scaffold sets to the build dir; the plugin now writes origin + base explicitly.
            return f"{raw}/{self._build_dir}"
        return raw.rstrip("/")

    def _manifest_path(self) -> Path:
        if self._build_dir:
            return self._public_dir / self._build_dir / self._manifest_name
        return self._public_dir / self._manifest_name

    def _load(self) -> _Manifest | None:
        """Read manifest.json, or return None when it was never there.

        Outside local it is read again only when its (mtime, size) changes, so ``vite build`` on
        a running server is picked up without a restart (and the Inertia version changes, so open
        pages reload). While a build has emptied the directory or is still writing the file, the
        last good manifest stays in use.
        """
        path = self._manifest_path()
        last = self._loaded
        try:
            st = path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            if last is not None and last.stamp == stamp:
                return last
            raw = path.read_bytes()
            entries = decode_json(raw)
            if not isinstance(entries, dict):
                raise ValueError(f"Vite manifest must be a JSON object: {path}")
        except OSError:
            return last
        except ValueError:
            if last is None:
                raise
            return last
        loaded = _Manifest(entries, hashlib.sha256(raw).hexdigest()[:12], stamp)
        if self._app_env != "local":
            self._loaded = loaded
        return loaded

    def manifest(self) -> dict[str, Any]:
        """Return the entries of Vite's manifest.json."""
        loaded = self._load()
        if loaded is None:
            raise FileNotFoundError(f"Vite manifest not found: {self._manifest_path()}")
        return loaded.entries

    def clear_cache(self) -> None:
        """Forget the loaded manifest, so the next call reads the file again."""
        self._loaded = None

    def version(self) -> str:
        """Return 'hmr' in local HMR mode, else a short SHA-256 of manifest.json.

        It is '' when there is no readable manifest, such as during the first build.
        """
        if self.is_hmr():
            return "hmr"
        try:
            loaded = self._load()
        except ValueError:
            return ""
        return loaded.version if loaded is not None else ""

    def _nonce_attr(self) -> str:
        if self._nonce_fn is None:
            return ""
        nonce = self._nonce_fn()
        if not nonce:
            return ""
        if _CTRL_CHARS_RE.search(nonce) is not None:
            raise ValueError("CSP nonce must not contain control characters.")
        return f' nonce="{escape(nonce)}"'

    def _asset_url(self, file_rel: str) -> str:
        clean = _validate_asset_path(file_rel)
        path = f"/{self._build_dir}/{clean}" if self._build_dir else f"/{clean}"
        return f"{self._asset_base}{path}" if self._asset_base else path

    def react_refresh(self) -> Markup:
        """Emit the Vite React Refresh preamble in local HMR mode; empty Markup otherwise."""
        if not self.is_hmr():
            return Markup("")
        hot = escape(self._read_hot_url())
        nonce = self._nonce_attr()
        return Markup(  # noqa: S704
            f'<script type="module"{nonce}>'
            f'import RefreshRuntime from "{hot}/@react-refresh"; '
            "RefreshRuntime.injectIntoGlobalHook(window); "
            "window.$RefreshReg$ = () => {}; "
            "window.$RefreshSig$ = () => (type) => type; "
            "window.__vite_plugin_react_preamble_installed__ = true;"
            "</script>"
        )

    def _collect_chunk(
        self,
        key: str,
        manifest: Mapping[str, Any],
        visited: set[str],
        preloads: list[str],
        stylesheets: list[str],
        *,
        is_entry: bool,
    ) -> str | None:
        if key in visited:
            return None
        visited.add(key)
        chunk = manifest.get(key)
        if not isinstance(chunk, Mapping):
            raise KeyError(f"Vite chunk not found in manifest: {key!r}")

        for imp in chunk.get("imports", ()):
            if isinstance(imp, str):
                self._collect_chunk(
                    imp,
                    manifest,
                    visited,
                    preloads,
                    stylesheets,
                    is_entry=False,
                )

        for css_file in chunk.get("css", ()):
            if isinstance(css_file, str):
                url = self._asset_url(css_file)
                if url not in stylesheets:
                    stylesheets.append(url)

        file_rel = chunk.get("file")
        if not isinstance(file_rel, str):
            raise ValueError(f"Vite manifest entry missing 'file': {key!r}")
        url = self._asset_url(file_rel)
        if file_rel.lower().endswith(".css"):
            if url not in stylesheets:
                stylesheets.append(url)
            return None
        if not is_entry and url not in preloads:
            preloads.append(url)
        return url if is_entry else None

    def tags(self, *entrypoints: str) -> Markup:
        """Emit script, modulepreload, and stylesheet tags for the given entrypoints."""
        if not entrypoints:
            return Markup("")
        nonce = self._nonce_attr()
        if self.is_hmr():
            hot = escape(self._read_hot_url())
            lines = [f'<script type="module" src="{hot}/@vite/client"{nonce}></script>']
            for entry in entrypoints:
                clean = _validate_asset_path(entry)
                lines.append(f'<script type="module" src="{hot}/{escape(clean)}"{nonce}></script>')
            return Markup("\n".join(lines))  # noqa: S704

        if self._app_env in ("local", "testing") and self._load() is None:
            return Markup("")

        manifest = self.manifest()
        visited: set[str] = set()
        preloads: list[str] = []
        stylesheets: list[str] = []
        scripts: list[str] = []
        for entry in entrypoints:
            clean = _validate_asset_path(entry)
            if clean not in manifest:
                raise KeyError(f"Vite entrypoint not found in manifest: {clean!r}")
            script_url = self._collect_chunk(
                clean,
                manifest,
                visited,
                preloads,
                stylesheets,
                is_entry=True,
            )
            if script_url is not None and script_url not in scripts:
                scripts.append(script_url)

        tags_out: list[str] = [
            f'<link rel="stylesheet" href="{escape(href)}"{nonce}>' for href in stylesheets
        ]
        tags_out.extend(
            f'<link rel="modulepreload" href="{escape(href)}"{nonce}>' for href in preloads
        )
        tags_out.extend(
            f'<script type="module" src="{escape(src)}"{nonce}></script>' for src in scripts
        )
        return Markup("\n".join(tags_out))  # noqa: S704
