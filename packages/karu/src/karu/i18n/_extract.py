"""Find text to translate in Python code, Jinja templates, and React files."""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import jinja2
from jinja2 import nodes

__all__ = ["Extraction", "Message", "extract_app", "function_name", "scan_calls", "scan_script"]

# Function name -> how many leading string arguments it takes.
_FUNCTIONS: Final[dict[str, int]] = {
    "_": 1,
    "gettext": 1,
    "gettext_noop": 1,
    "ngettext": 2,
    "pgettext": 2,
    "npgettext": 3,
}
_SKIPPED_ANYWHERE: Final = frozenset({"__pycache__", "node_modules"})
# Only at the top of the app: inside it, these are ordinary names.
_SKIPPED_AT_ROOT: Final = frozenset({"build", "dist", "locales", "public", "storage", "tests"})
_SCRIPT_SUFFIXES: Final = (".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte")
_SCRIPT_CALL_RE: Final = re.compile(rf"(?<![\w$])({'|'.join(_FUNCTIONS)})\s*\(")
_SCRIPT_GAP: Final = r"(?:\s|//[^\n]*\n|/\*.*?\*/)*+"
_SCRIPT_STRING_RE: Final = re.compile(
    _SCRIPT_GAP
    + r"""(?:"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\$]|\\.|\$(?!\{))*)`)"""
    + _SCRIPT_GAP
    + r"([,)])",
    re.DOTALL,
)
# What matters for reading an argument: gaps, whole strings, brackets, and other characters.
_SCRIPT_PIECE_RE: Final = re.compile(
    r"""\s+|//[^\n]*|/\*.*?\*/"""
    r"""|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|.""",
    re.DOTALL,
)
# What can stand before a value, at the start ("") or after an operator that picks one.
_SCRIPT_BEFORE_VALUE: Final = ("", "(", "?", ":", "|", "&", "+")
_SCRIPT_ESCAPE_RE: Final = re.compile(
    r"\\(?:u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(\r?\n)|(.))", re.DOTALL
)
_SCRIPT_ESCAPES: Final = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
_NOT_LITERAL: Final = "the text must be a plain string, so that it can be found"
_TOO_EARLY: Final = "runs when the module loads, before a language is known; use gettext_noop()"

type Call = tuple[int, str, tuple[str, ...] | None]


@dataclass(slots=True)
class Message:
    """One text to translate and the places that use it."""

    msgid: str
    plural: str | None = None
    context: str | None = None
    references: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Extraction:
    """Messages found for one or more domains, and calls and files that could not be read."""

    messages: dict[str, dict[tuple[str | None, str], Message]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    def add(self, domain: str, path: str, call: Call) -> None:
        """Record one call, as a message or as a problem."""
        line, name, strings = call
        where = f"{path}:{line}"
        if strings is None:
            self.problems.append(f"{where}: {name}(): {_NOT_LITERAL}")
            return
        context, rest = (strings[0], strings[1:]) if "pgettext" in name else (None, strings)
        if not rest[0]:
            return  # A file can't hold an empty message, and it needs no translation.
        plural = rest[1] if len(rest) > 1 else None
        found = self.messages.setdefault(domain, {})
        message = found.setdefault((context, rest[0]), Message(rest[0], plural, context))
        if plural is not None and message.plural not in (None, plural):
            self.problems.append(f"{where}: {rest[0]!r} already has the plural {message.plural!r}")
        message.plural = message.plural or plural
        if path not in message.references:
            message.references.append(path)


def function_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    # ``i18n.gettext(...)``, but not ``something._(...)``.
    return node.attr if isinstance(node, ast.Attribute) and node.attr != "_" else None


def _is_text(node: ast.expr) -> bool:
    """Whether ``node`` is text or puts text together, unlike ``row["status"]``."""
    match node:
        case ast.Constant(value=str()) | ast.JoinedStr():
            return True
        case ast.BinOp(left=first, right=second) | ast.IfExp(body=first, orelse=second):
            return _is_text(first) or _is_text(second)
        case ast.BoolOp(values=choices):
            return any(map(_is_text, choices))
        case ast.Call(func=ast.Attribute(value=owner)):  # "Hi {}".format(name)
            return _is_text(owner)
        case _:
            return False


def _is_template_text(node: nodes.Node) -> bool:
    """Do the same as ``_is_text`` for a Jinja expression."""
    match node:
        case nodes.Const(value=str()):
            return True
        case nodes.Concat(nodes=parts):
            return any(map(_is_template_text, parts))
        case nodes.BinExpr(left=first, right=second):
            return _is_template_text(first) or _is_template_text(second)
        case nodes.CondExpr(expr1=first, expr2=second):
            return _is_template_text(first) or (second is not None and _is_template_text(second))
        case nodes.Filter(node=nodes.Node() as owner):  # "Hi %s"|format(name)
            return _is_template_text(owner)
        case nodes.Call(node=nodes.Getattr(node=owner)):
            return _is_template_text(owner)
        case _:
            return False


def scan_calls(tree: ast.AST, names: Mapping[str, int]) -> Iterator[Call]:
    """Yield each call to one of ``names``, with ``None`` for text built from pieces.

    Calls that only pass variables are skipped: ``gettext_noop`` marks their text elsewhere.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = function_name(node.func)
        if name is None or name not in names:
            continue
        args = node.args[: names[name]]
        strings = tuple(
            a.value for a in args if isinstance(a, ast.Constant) and isinstance(a.value, str)
        )
        if len(strings) == names[name]:
            yield node.lineno, name, strings
        elif any(map(_is_text, args)):
            yield node.lineno, name, None


def _module_level_calls(tree: ast.AST) -> set[int]:
    """Return the lines of translation calls that run while the module is imported."""
    lines: set[int] = set()
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # The body runs later, but decorators and default values run now.
            pending.extend((*node.decorator_list, *node.args.defaults))
            pending.extend(d for d in node.args.kw_defaults if d is not None)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Call) and function_name(node.func) in _FUNCTIONS:
            lines.add(node.lineno)
        pending.extend(ast.iter_child_nodes(node))
    return lines


def _scan_python(path: Path, where: str, out: Extraction) -> None:
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError) as exc:
        out.unreadable.append(f"{where}: {exc}")
        return
    too_early = _module_level_calls(tree)
    for call in scan_calls(tree, _FUNCTIONS):
        line, name, strings = call
        if strings is not None and line in too_early and name != "gettext_noop":
            out.problems.append(f"{where}:{line}: {name}(): {_TOO_EARLY}")
        out.add("messages", where, call)


def _template_calls(tree: nodes.Template) -> Iterator[Call]:
    for call in tree.find_all(nodes.Call):
        if not isinstance(call.node, nodes.Name) or call.node.name not in _FUNCTIONS:
            continue
        name = call.node.name
        args = call.args[: _FUNCTIONS[name]]
        strings = tuple(
            a.value for a in args if isinstance(a, nodes.Const) and isinstance(a.value, str)
        )
        if len(strings) == _FUNCTIONS[name]:
            yield call.lineno, name, strings
        elif any(map(_is_template_text, args)):
            yield call.lineno, name, None


def _scan_template(env: jinja2.Environment, path: Path, where: str, out: Extraction) -> None:
    try:
        tree = env.parse(path.read_text(encoding="utf-8"))
    except (OSError, jinja2.TemplateSyntaxError, UnicodeDecodeError) as exc:
        out.unreadable.append(f"{where}: {exc}")
        return
    for call in _template_calls(tree):
        out.add("messages", where, call)


def _unescape_script(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        code = match[1] or match[2] or match[3]
        if code:
            return chr(int(code, 16))
        return "" if match[4] else _SCRIPT_ESCAPES.get(match[5], match[5])

    unescaped = _SCRIPT_ESCAPE_RE.sub(replace, text)
    # An emoji may be written as two escapes, which are one character in Python.
    return unescaped.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _script_argument_has_text(source: str, position: int) -> bool:
    """Whether the argument is text or chooses between texts: ``busy ? "Saving" : "Save"``.

    Text inside brackets, as in ``labels["title"]``, or in a comparison doesn't count.
    """
    groups: list[bool] = []  # For each open bracket, whether it only groups: ("Save").
    before = ""
    for match in _SCRIPT_PIECE_RE.finditer(source, position):
        piece = match[0]
        if piece.isspace() or piece.startswith(("//", "/*")):
            continue
        starts_value = before in _SCRIPT_BEFORE_VALUE
        if piece[0] in "\"'`" and len(piece) > 1:
            if starts_value and all(groups):
                return True
        elif piece in "([{":
            groups.append(piece == "(" and starts_value)
        elif piece in ")]}":
            if not groups:
                return False
            groups.pop()
        elif piece in ",;" and not groups:
            return False
        before = piece
    return False


def scan_script(source: str) -> Iterator[Call]:
    """Yield translation calls in JavaScript or TypeScript.

    This matches calls by their text, not with a full parser, so a call inside a comment counts
    too. Calls that start with a variable, and definitions, are skipped.
    """
    for call in _SCRIPT_CALL_RE.finditer(source):
        name, position = call[1], call.end()
        if not _script_argument_has_text(source, position):
            continue
        strings: list[str] = []
        while len(strings) < _FUNCTIONS[name]:
            part = _SCRIPT_STRING_RE.match(source, position)
            if part is None:
                break
            raw = next(g for g in (part[1], part[2], part[3]) if g is not None)
            strings.append(_unescape_script(raw))
            position = part.end()
            if part[4] == ")":
                break
        line = source.count("\n", 0, call.start()) + 1
        complete = len(strings) == _FUNCTIONS[name]
        yield line, name, tuple(strings) if complete else None


def _scan_script_file(path: Path, where: str, out: Extraction) -> None:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        out.unreadable.append(f"{where}: {exc}")
        return
    for call in scan_script(source):
        out.add("frontend", where, call)


def _walk(root: Path) -> Iterable[Path]:
    for folder, subfolders, files in os.walk(root):
        skipped = _SKIPPED_ANYWHERE
        if Path(folder) == root:
            skipped |= _SKIPPED_AT_ROOT
        subfolders[:] = sorted(
            d
            for d in subfolders
            if d not in skipped
            and not d.startswith(".")
            and not (Path(folder) / d / "pyvenv.cfg").exists()
        )
        yield from (Path(folder) / f for f in sorted(files) if not f.startswith("."))


def extract_app(root: Path, views: Any) -> Extraction:
    """Collect the messages of the app in ``root``; ``views`` is its ``ViewEngine``."""
    out = Extraction()
    for path in _walk(root):
        where = path.relative_to(root).as_posix()
        if path.suffix == ".py":
            _scan_python(path, where, out)
        elif path.suffix in _SCRIPT_SUFFIXES:
            _scan_script_file(path, where, out)
    views_dir = Path(views.views_dir)
    for name in views.env.list_templates():
        if "::" in name or "/." in f"/{name}":  # A package's own view, or a hidden file.
            continue
        path = views_dir / name
        where = (path.relative_to(root) if path.is_relative_to(root) else path).as_posix()
        _scan_template(views.env, path, where, out)
    return out
