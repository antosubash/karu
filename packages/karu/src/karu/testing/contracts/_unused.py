"""Files that nothing uses, for :func:`~karu.testing.contracts.contract_app_structure`.

They are found by name in the code, so a page that is only rendered under a computed name belongs
in ``exempt``.
"""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

__all__ = ["Code", "unused_pages", "unused_templates"]

_SOURCES = (".tsx", ".ts", ".jsx", ".js", ".vue", ".svelte")
_PAGES = (".tsx", ".jsx", ".vue", ".svelte")
# `from "x"`, `import "x"` and `import("x")` of a file of the app's own.
_IMPORT = re.compile(
    r"""(?:\bfrom|\bimport)\s*\(?\s*["']((?:\.{1,2}|@|~|/resources/js)/[^"']+)["']"""
)
_ALIASES = ("@/", "~/", "/resources/js/")
# Files beside the pages that are no pages: tests and stories.
_ASIDE_NAMES = (".test.", ".spec.", ".stories.")
_ASIDE_FOLDERS = {"__tests__", "__mocks__"}


@dataclass(frozen=True, slots=True)
class Code:
    """The names and the strings that each file under ``app/`` mentions."""

    names: dict[str, frozenset[str]]
    strings: frozenset[str]

    @classmethod
    def read(cls, root: Path) -> Code:
        names: dict[str, frozenset[str]] = {}
        strings: set[str] = set()
        for path in (root / "app").rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except SyntaxError:
                continue
            found: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    found.add(node.id)
                elif isinstance(node, ast.Attribute):
                    found.add(node.attr)
                elif isinstance(node, ast.alias):
                    found.add(node.name)
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    strings.add(node.value)
            names[path.relative_to(root).as_posix()] = frozenset(found)
        return cls(names, frozenset(strings))

    def mentions(self, name: str, *, besides: tuple[str, ...]) -> bool:
        """Whether a file other than ``besides`` mentions ``name``."""
        return any(name in found for path, found in self.names.items() if path not in besides)


def unused_pages(root: Path, code: Code, *, framework: str) -> Iterator[str]:
    """Pages that no code renders and no other file imports, as paths from ``root``.

    ``framework`` is the page that Karu renders by itself, for errors.
    """
    scripts = root / "resources" / "js"
    pages = scripts / "pages"
    if not pages.is_dir():
        return
    imported: set[str] = set()
    for source in scripts.rglob("*"):
        if source.suffix not in _SOURCES or not source.is_file():
            continue
        folder = source.parent.relative_to(scripts).as_posix()
        for target in _IMPORT.findall(source.read_text(encoding="utf-8")):
            alias = next((alias for alias in _ALIASES if target.startswith(alias)), None)
            path = target.removeprefix(alias) if alias else posixpath.join(folder, target)
            imported.add(_stem(posixpath.normpath(path)))
    for page in sorted(pages.rglob("*")):
        if page.suffix not in _PAGES or any(part in page.name for part in _ASIDE_NAMES):
            continue
        if _ASIDE_FOLDERS.intersection(page.relative_to(pages).parts):
            continue
        name = page.relative_to(pages).with_suffix("").as_posix()
        path = f"pages/{name}"
        if name == framework or name in code.strings:
            continue
        if path in imported or path.removesuffix("/index") in imported:
            continue
        yield page.relative_to(root).as_posix()


def _stem(path: str) -> str:
    stem, suffix = posixpath.splitext(path)
    return stem if suffix in _SOURCES else path


def unused_templates(root: Path, code: Code) -> Iterator[str]:
    """Templates under ``resources/views/pages`` that no code or other template names."""
    views = root / "resources" / "views"
    pages = views / "pages"
    if not pages.is_dir():
        return
    mentioned = {_view_name(text) for text in code.strings}
    for source in views.rglob("*"):
        if source.is_file():
            text = source.read_text(encoding="utf-8", errors="replace")
            mentioned.update(map(_view_name, re.findall(r"""["']([\w./-]+)["']""", text)))
    for template in sorted(pages.rglob("*.html")):
        if _view_name(template.relative_to(views).as_posix()) not in mentioned:
            yield template.relative_to(root).as_posix()


def _view_name(text: str) -> str:
    """``pages.posts.index`` and ``pages/posts/index.html`` name the same template."""
    return text.removesuffix(".html").replace(".", "/")
