"""Automated maintainability invariants for Karu's production source tree."""

from __future__ import annotations

import ast
import copy
from collections import defaultdict
from pathlib import Path

from karu.console.builtin import default_commands, standalone_commands

KARU_SRC = Path(__file__).resolve().parents[2] / "packages" / "karu" / "src" / "karu"
MAX_FILE_LINES = 600

BANNED_MODULE_PREFIXES = ("alembic.op", "sqlalchemy.orm", "pickle")
# Where SQLAlchemy's ORM belongs. Everything else opens sessions with `db.session()`.
ORM_MODULES = ("db/_session.py", "orm/", "testing/contracts/", "_starter_template/")
BANNED_IMPORT_NAMES = frozenset(
    {
        "BaseHTTPMiddleware",
        "CORSMiddleware",
        "StaticFiles",
        "TrustedHostMiddleware",
    }
)
BANNED_FROM_IMPORTS: dict[str, frozenset[str]] = {
    "alembic": frozenset({"op"}),
    "sqlalchemy": frozenset({"orm"}),
    "hashlib": frozenset({"sha1"}),
}


def _iter_karu_py_files() -> list[Path]:
    return sorted(KARU_SRC.rglob("*.py"))


def _matches_prefix(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(f"{prefix}.")


def _find_banned_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(KARU_SRC)
    may_use_orm = rel.as_posix().startswith(ORM_MODULES)
    prefixes = [p for p in BANNED_MODULE_PREFIXES if not (may_use_orm and p == "sqlalchemy.orm")]
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for prefix in prefixes:
                    if _matches_prefix(alias.name, prefix):
                        hits.append(f"{rel}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for prefix in prefixes:
                if _matches_prefix(mod, prefix):
                    hits.append(f"{rel}:{node.lineno}: from {mod} import ...")
            banned_members = BANNED_FROM_IMPORTS.get(mod)
            for alias in node.names:
                if alias.name in BANNED_IMPORT_NAMES or (
                    banned_members is not None and alias.name in banned_members
                ):
                    hits.append(f"{rel}:{node.lineno}: from {mod} import {alias.name}")
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "hashlib"
            and node.attr == "sha1"
        ):
            hits.append(f"{rel}:{node.lineno}: hashlib.sha1")
    return hits


class _FunctionNormalizer(ast.NodeTransformer):
    """Canonicalize parameter names, local bindings, and annotations for AST equality."""

    def __init__(self) -> None:
        self._names: dict[str, str] = {}

    def bind(self, name: str) -> str:
        if name not in self._names:
            self._names[name] = f"v{len(self._names)}"
        return self._names[name]

    def visit_arg(self, node: ast.arg) -> ast.arg:
        node.arg = self.bind(node.arg)
        node.annotation = None
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        node.annotation = ast.Name(id="_", ctx=ast.Load())
        return self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> ast.Name:
        if isinstance(node.ctx, ast.Store):
            node.id = self.bind(node.id)
        elif node.id in self._names:
            node.id = self._names[node.id]
        return node


def _normalized_function_key(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    span = (node.end_lineno or node.lineno) - node.lineno + 1
    if span < 5:
        return None
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) < 2:
        return None
    if all(
        isinstance(stmt, ast.Pass)
        or (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is Ellipsis
        )
        for stmt in body
    ):
        return None
    clone = copy.deepcopy(node)
    clone.name = "FN"
    clone.returns = None
    clone.decorator_list = []
    normalizer = _FunctionNormalizer()
    for arg in (*clone.args.posonlyargs, *clone.args.args, *clone.args.kwonlyargs):
        arg.arg = normalizer.bind(arg.arg)
        arg.annotation = None
    if clone.args.vararg is not None:
        clone.args.vararg.arg = normalizer.bind(clone.args.vararg.arg)
        clone.args.vararg.annotation = None
    if clone.args.kwarg is not None:
        clone.args.kwarg.arg = normalizer.bind(clone.args.kwarg.arg)
        clone.args.kwarg.annotation = None
    clone.body = [normalizer.visit(stmt) for stmt in body]
    return ast.dump(clone, include_attributes=False)


def test_all_karu_source_files_stay_within_line_limit() -> None:
    oversized = [
        f"{path.relative_to(KARU_SRC)}: {len(path.read_text(encoding='utf-8').splitlines())} lines"
        for path in _iter_karu_py_files()
        if len(path.read_text(encoding="utf-8").splitlines()) > MAX_FILE_LINES
    ]
    assert not oversized, f"Files exceeding {MAX_FILE_LINES} lines:\n" + "\n".join(oversized)


def test_no_banned_imports_in_karu_source() -> None:
    violations: list[str] = []
    for path in _iter_karu_py_files():
        violations.extend(_find_banned_imports(path))
    assert not violations, "Banned imports found:\n" + "\n".join(violations)


def test_no_duplicate_top_level_helper_functions() -> None:
    buckets: dict[str, list[str]] = defaultdict(list)
    bucket_files: dict[str, set[Path]] = defaultdict(set)
    for path in _iter_karu_py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(KARU_SRC)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                key = _normalized_function_key(node)
                if key is not None:
                    buckets[key].append(f"{rel}:{node.lineno}:{node.name}")
                    bucket_files[key].add(path)
    duplicates = [
        ", ".join(locations) for key, locations in buckets.items() if len(bucket_files[key]) >= 2
    ]
    assert not duplicates, "Duplicate top-level functions found:\n" + "\n".join(sorted(duplicates))


def test_all_registered_cli_commands_define_metadata() -> None:
    seen: dict[str, object] = {}
    for cmd in (*standalone_commands(), *default_commands()):
        seen[cmd.name] = cmd
    missing: list[str] = []
    for name, cmd in sorted(seen.items()):
        for field_name in ("name", "description"):
            value = getattr(cmd, field_name, None)
            if not isinstance(value, str) or not value.strip():
                missing.append(f"{type(cmd).__name__} ({name!r}) missing non-empty {field_name!r}")
    assert not missing, "CLI commands missing metadata:\n" + "\n".join(missing)


_HTTP_CLIENT_EXEMPT = frozenset({"testing/client.py", "httpclient/client.py"})


def _imports_httpx_async_client(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "httpx2":
            for alias in node.names:
                if alias.name == "AsyncClient":
                    names.add(alias.asname or alias.name)
    return names


def _is_async_client_call(node: ast.Call, direct_names: set[str]) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "AsyncClient":
        return isinstance(func.value, ast.Name) and func.value.id == "httpx2"
    return isinstance(func, ast.Name) and func.id in direct_names


def _imports_http_fake_helpers(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (
            "karu._internal.fakes",
            "karu.httpclient._helpers",
        ):
            for alias in node.names:
                if alias.name in ("active_http_fake", "resolve_http_transport"):
                    names.add(alias.asname or alias.name)
    return names


def _walk_current_scope(node: ast.AST) -> list[ast.AST]:
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(node))
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        out.append(cur)
        stack.extend(ast.iter_child_nodes(cur))
    return out


def _calls_http_fake_helper(node: ast.AST, helper_names: set[str]) -> bool:
    return any(
        isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id in helper_names
        for sub in _walk_current_scope(node)
    )


def test_outbound_async_clients_check_active_http_fake() -> None:
    violations: list[str] = []
    for path in _iter_karu_py_files():
        rel = path.relative_to(KARU_SRC).as_posix()
        if rel in _HTTP_CLIENT_EXEMPT:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        direct_names = _imports_httpx_async_client(tree)
        helper_names = _imports_http_fake_helpers(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            name = "<lambda>" if isinstance(node, ast.Lambda) else node.name
            has_call = any(
                isinstance(sub, ast.Call) and _is_async_client_call(sub, direct_names)
                for sub in _walk_current_scope(node)
            )
            if has_call and not _calls_http_fake_helper(node, helper_names):
                violations.append(f"{rel}:{node.lineno}: {name}")
    assert not violations, (
        "Functions constructing httpx2.AsyncClient without calling active_http_fake/"
        "resolve_http_transport:\n" + "\n".join(violations)
    )
