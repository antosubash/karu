"""Per-instance synchronous Jinja2 view engine with namespaced overrides and safety guards."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, cast

import jinja2
from jinja2 import BaseLoader, Environment, TemplateNotFound, select_autoescape

from karu._internal.errors import KaruError
from karu._internal.scope import UnitScope, current_unit, require_unit
from karu.view._ssr_helpers import register_ssr_helpers
from karu.web.response import Response, html
from karu.web.static import resolve_static_file

__all__ = [
    "VIEW_SHARED_EXTRA_KEY",
    "ViewEngine",
    "ViewNotFoundError",
    "share_on_unit",
    "validate_namespace",
]

VIEW_SHARED_EXTRA_KEY = "karu_view_shared"
_logger = logging.getLogger("karu.view")
_NAMESPACE_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_TEXT_EXTENSIONS: tuple[str, ...] = (".txt.jinja2", ".txt.jinja", ".txt")
_HTML_EXTENSIONS: tuple[str, ...] = (".html.jinja2", ".html.jinja", ".html", ".jinja2", ".jinja")
_LOOKUP_EXTENSIONS: tuple[str, ...] = (*_HTML_EXTENSIONS, *_TEXT_EXTENSIONS)
# Longest first, so that "a.txt.jinja" is a text template and not a ".jinja" one.
_MATCH_EXTENSIONS: tuple[str, ...] = (*_TEXT_EXTENSIONS, *_HTML_EXTENSIONS)


class ViewNotFoundError(KaruError):
    """Raised when a requested view template cannot be found or is rejected."""


def validate_namespace(ns: str) -> str:
    """Validate a view or vendor-asset namespace identifier."""
    if not isinstance(ns, str) or not _NAMESPACE_RE.fullmatch(ns):
        raise ValueError(
            f"Invalid namespace {ns!r}; expected characters matching ^[a-zA-Z0-9_-]+$."
        )
    return ns


def share_on_unit(unit: UnitScope, key: str, value: Any) -> None:
    """Attach request-scoped view context to the given UnitScope."""
    existing = unit.get_extra(VIEW_SHARED_EXTRA_KEY)
    if not isinstance(existing, dict):
        existing = {}
        unit.set_extra(VIEW_SHARED_EXTRA_KEY, existing)
    existing[key] = value


def _candidate_rel_paths(raw_name: str) -> list[str]:
    """Convert dot-notation or direct template path to validated relative candidates."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name or raw_name.startswith("/"):
        return []

    ext = ""
    stem = raw_name
    for known in _MATCH_EXTENSIONS:
        if raw_name.endswith(known):
            ext = known
            stem = raw_name[: -len(known)]
            break

    if not stem or stem.startswith(".") or stem.endswith("."):
        return []

    raw_segments = stem.split("/")
    parts: list[str] = []
    for seg in raw_segments:
        if not seg or seg in {".", ".."}:
            return []
        dot_parts = seg.split(".")
        if any(not dp or dp in {".", ".."} for dp in dot_parts):
            return []
        parts.extend(dot_parts)

    rel_stem = "/".join(parts)
    if ext:
        return [f"{rel_stem}{ext}"]
    return [f"{rel_stem}{candidate_ext}" for candidate_ext in _LOOKUP_EXTENSIONS]


def _parse_template_name(template: str) -> tuple[str | None, str] | None:
    """Split an optional 'namespace::name' reference and validate basic syntax."""
    if not isinstance(template, str) or not template or "\x00" in template:
        return None
    if "::" in template:
        pieces = template.split("::")
        if len(pieces) != 2:
            return None
        ns, rel = pieces
        if not _NAMESPACE_RE.fullmatch(ns):
            return None
        return ns, rel
    return None, template


class _WarnUndefined(jinja2.Undefined):
    """Warn when a missing variable is shown or looped over, which is usually a typo.

    Testing for one, with ``{% if x %}``, ``is defined`` or ``|default``, stays silent.
    """

    __slots__ = ()

    def _warn(self) -> None:
        _logger.warning("view.undefined: %s, so nothing was rendered", self._undefined_message)

    def __str__(self) -> str:
        self._warn()
        return super().__str__()

    def __iter__(self) -> Iterator[Any]:
        self._warn()
        return super().__iter__()

    def __len__(self) -> int:
        self._warn()
        return super().__len__()

    def __bool__(self) -> bool:
        return False  # otherwise Python asks __len__, which warns


_RESOLVED_CACHE_MAX = 1024


class _KaruLoader(BaseLoader):
    """Jinja2 loader supporting dot-notation, namespaces, app overrides, and containment."""

    def __init__(
        self,
        views_dir: Path,
        namespaces: dict[str, Path],
        *,
        cache_resolved: bool = False,
    ) -> None:
        self._views_dir = views_dir
        self._namespaces = namespaces
        self._cache_resolved = cache_resolved
        self._env: Environment | None = None
        self._resolved: dict[str, Path] = {}

    def _caching(self) -> bool:
        return not self._env.auto_reload if self._env is not None else self._cache_resolved

    def clear_cache(self) -> None:
        self._resolved.clear()

    def _search_roots(self, ns: str | None) -> list[Path]:
        if ns is None:
            return [self._views_dir]
        roots = [self._views_dir / "vendor" / ns]
        if ns in self._namespaces:
            roots.append(self._namespaces[ns])
        return roots

    def resolve(self, template: str) -> Path | None:
        if not isinstance(template, str):
            return None
        caching = self._caching()
        if caching and (cached := self._resolved.get(template)) is not None:
            return cached
        parsed = _parse_template_name(template)
        if parsed is None:
            return None
        ns, raw_rel = parsed
        candidates = _candidate_rel_paths(raw_rel)
        if not candidates:
            return None
        for root in self._search_roots(ns):
            if not root.is_dir():
                continue
            for rel in candidates:
                found = resolve_static_file(root, rel, block_dotfiles=False)
                if found is not None:
                    if caching:
                        if len(self._resolved) >= _RESOLVED_CACHE_MAX:
                            self._resolved.pop(next(iter(self._resolved)))
                        self._resolved[template] = found
                    return found
        return None

    def get_source(
        self,
        environment: Environment,
        template: str,
    ) -> tuple[str, str, Callable[[], bool]]:
        path = self.resolve(template)
        if path is None:
            raise TemplateNotFound(template)
        source = path.read_text(encoding="utf-8")
        try:
            mtime = path.stat().st_mtime_ns
        except OSError as exc:
            raise TemplateNotFound(template) from exc

        def uptodate() -> bool:
            try:
                return self.resolve(template) == path and path.stat().st_mtime_ns == mtime
            except OSError:
                return False

        return source, str(path), uptodate

    def list_templates(self) -> list[str]:
        found: set[str] = set()
        for rel in self._iter_dir(self._views_dir):
            found.add(rel)
        for ns, ns_dir in self._namespaces.items():
            for rel in self._iter_dir(ns_dir):
                found.add(f"{ns}::{rel}")
        return sorted(found)

    @staticmethod
    def _iter_dir(root: Path) -> Iterator[str]:
        if not root.is_dir():
            return
        resolved_root = root.resolve()
        for item in root.rglob("*"):
            if not item.name.endswith(_MATCH_EXTENSIONS):
                continue
            try:
                resolved = item.resolve()
            except (OSError, ValueError):
                continue
            if resolved.is_relative_to(resolved_root) and resolved.is_file():
                yield item.relative_to(root).as_posix()


class ViewEngine:
    """Per-instance synchronous Jinja2 rendering engine with zero global mutable state."""

    def __init__(
        self,
        views_dir: str | Path,
        *,
        app_env: str = "production",
        debug: bool = False,
    ) -> None:
        self._views_dir = Path(views_dir)
        self._namespaces: dict[str, Path] = {}
        self._shared: dict[str, Any] = {}
        auto_reload = app_env == "local" or debug
        self._loader = _KaruLoader(
            self._views_dir,
            self._namespaces,
            cache_resolved=not auto_reload,
        )
        base_autoescape = select_autoescape(["html", "xml", "jinja", "jinja2"])

        def _autoescape(template_name: str | None) -> bool:
            if template_name is None:
                return base_autoescape(None)
            resolved = self._loader.resolve(template_name)
            name = resolved.name if resolved is not None else template_name
            if name.endswith(_TEXT_EXTENSIONS):
                return False
            return base_autoescape(name)

        self.env = Environment(
            loader=self._loader,
            enable_async=False,
            auto_reload=auto_reload,
            # Wraps select_autoescape after resolving dot-notation names to real filenames.
            autoescape=_autoescape,  # noqa: S701
            undefined=(
                _WarnUndefined if app_env in ("local", "testing") or debug else jinja2.Undefined
            ),
        )
        self._loader._env = self.env
        register_ssr_helpers(self)

    @property
    def views_dir(self) -> Path:
        return self._views_dir

    def register_namespace(self, ns: str, path: str | Path) -> None:
        valid_ns = validate_namespace(ns)
        self._namespaces[valid_ns] = Path(path)
        self._loader.clear_cache()
        if self.env.cache is not None:
            self.env.cache.clear()

    def namespaces(self) -> dict[str, Path]:
        return dict(self._namespaces)

    def register_function(self, name: str, fn: Callable[..., Any]) -> None:
        cast("dict[str, Any]", self.env.globals)[name] = fn

    def register_filter(self, name: str, fn: Callable[..., Any]) -> None:
        cast("dict[str, Any]", self.env.filters)[name] = fn

    def share(self, key: str, value: Any) -> None:
        self._shared[key] = value

    def share_request(self, key: str, value: Any) -> None:
        unit = require_unit("ViewEngine.share_request")
        share_on_unit(unit, key, value)

    def exists(self, name: str) -> bool:
        return self._loader.resolve(name) is not None

    def render(self, name: str, data: Mapping[str, Any] | None = None) -> str:
        context: dict[str, Any] = dict(self._shared)
        unit = current_unit()
        if unit is not None:
            req_shared = unit.get_extra(VIEW_SHARED_EXTRA_KEY)
            if isinstance(req_shared, Mapping):
                context.update(req_shared)
        if data is not None:
            context.update(data)
        try:
            template = self.env.get_template(name)
        except jinja2.TemplateNotFound as exc:
            raise ViewNotFoundError(f"View template not found: {name!r}.") from exc
        return template.render(context)

    def view(
        self,
        name: str,
        data: Mapping[str, Any] | None = None,
        *,
        status: int = 200,
    ) -> Response:
        resolved = self._loader.resolve(name)
        if resolved is not None and resolved.name.endswith(_TEXT_EXTENSIONS):
            raise ViewNotFoundError(
                f"Plain-text template {name!r} cannot be rendered as an HTML response; "
                "use views.render() instead."
            )
        return html(self.render(name, data), status=status)
