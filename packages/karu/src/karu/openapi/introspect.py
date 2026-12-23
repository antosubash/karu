"""Runtime AST and middleware introspection helpers for OpenAPI generation."""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

__all__ = [
    "InferredValidation",
    "RouteMiddlewareHints",
    "infer_handler_validation",
    "inspect_route_middleware",
    "resolve_route_middleware",
]


@dataclass(frozen=True, slots=True)
class InferredValidation:
    """Pydantic models inferred from in-body ``await req.validate(...)`` calls."""

    body: type[BaseModel] | None = None
    query: type[BaseModel] | None = None


@dataclass(frozen=True, slots=True)
class RouteMiddlewareHints:
    """OpenAPI security and error-response hints derived from route middleware."""

    requires_auth: bool = False
    throttled: bool = False
    precognitive: bool = False


def _is_pydantic_model(obj: Any) -> bool:
    return isinstance(obj, type) and issubclass(obj, BaseModel)


def _resolve_ast_expr(
    node: ast.AST,
    nonlocals: Mapping[str, Any],
    globals_ns: Mapping[str, Any],
) -> Any:
    if isinstance(node, ast.Name):
        if node.id in nonlocals:
            return nonlocals[node.id]
        return globals_ns.get(node.id)
    if isinstance(node, ast.Attribute):
        parent = _resolve_ast_expr(node.value, nonlocals, globals_ns)
        if parent is None:
            return None
        return getattr(parent, node.attr, None)
    return None


def _extract_model_arg(call: ast.Call) -> ast.AST | None:
    if call.args:
        return call.args[0]
    for kw in call.keywords:
        if kw.arg in ("cls", "schema", "model"):
            return kw.value
    return None


def _walk_own_body(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """Return AST nodes inside ``fn_node`` without descending into nested defs/classes."""
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = list(reversed(fn_node.body))
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        nodes.append(current)
        stack.extend(reversed(list(ast.iter_child_nodes(current))))
    return nodes


def infer_handler_validation(handler: Any) -> InferredValidation:
    """Inspect a handler's AST for ``await <req>.validate(Model)`` / ``validate_query(Model)``."""
    target = handler
    try:
        target = inspect.unwrap(handler)
    except Exception:
        target = handler

    try:
        source = textwrap.dedent(inspect.getsource(target))
        tree = ast.parse(source)
    except (OSError, TypeError, IndentationError, SyntaxError):
        return InferredValidation()

    fn_node = next(
        (n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))),
        None,
    )
    if fn_node is None:
        return InferredValidation()

    try:
        nonlocals: Mapping[str, Any] = dict(inspect.getclosurevars(target).nonlocals)
    except (TypeError, ValueError):
        nonlocals = {}
    raw_globals = getattr(target, "__globals__", None)
    globals_ns: Mapping[str, Any] = raw_globals if isinstance(raw_globals, Mapping) else {}

    body_model: type[BaseModel] | None = None
    query_model: type[BaseModel] | None = None

    for node in _walk_own_body(fn_node):
        if not isinstance(node, ast.Await):
            continue
        call = node.value
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        method_name = call.func.attr
        if method_name not in ("validate", "validate_query"):
            continue
        arg_node = _extract_model_arg(call)
        if arg_node is None:
            continue
        resolved = _resolve_ast_expr(arg_node, nonlocals, globals_ns)
        if not _is_pydantic_model(resolved):
            continue
        if method_name == "validate" and body_model is None:
            body_model = resolved
        elif method_name == "validate_query" and query_model is None:
            query_model = resolved
        if body_model is not None and query_model is not None:
            break

    return InferredValidation(body=body_model, query=query_model)


def resolve_route_middleware(app: Any, route: Any) -> tuple[Any, ...]:
    """Resolve the full middleware tuple (global + stack - without + route) for a route."""
    mw_stacks = getattr(app, "_middleware", None)
    global_items: tuple[Any, ...] = ()
    stack_items: tuple[Any, ...] = ()
    if mw_stacks is not None:
        global_items = tuple(mw_stacks.global_.items())
        stack_items = tuple(
            mw_stacks.for_name(route.stack).without(getattr(route, "without_middleware", ()))
        )
    route_items = tuple(getattr(route, "middleware", ()))
    return (*global_items, *stack_items, *route_items)


def inspect_route_middleware(app: Any, route: Any) -> RouteMiddlewareHints:
    """Derive OpenAPI security and error-response hints from a route's resolved middleware."""
    from karu.auth.middleware import Authenticate
    from karu.auth.via import ViaGuard
    from karu.rate.middleware import Throttle
    from karu.validation.precognition import HandlePrecognition

    requires_auth = False
    throttled = False
    precognitive = bool(getattr(route, "precognitive", False))

    for mw in resolve_route_middleware(app, route):
        if (
            isinstance(mw, Authenticate)
            or mw is Authenticate
            or (isinstance(mw, ViaGuard) and not getattr(mw, "_optional", False))
        ):
            requires_auth = True
        if isinstance(mw, Throttle) or mw is Throttle:
            throttled = True
        if isinstance(mw, HandlePrecognition) or mw is HandlePrecognition:
            precognitive = True

    return RouteMiddlewareHints(
        requires_auth=requires_auth,
        throttled=throttled,
        precognitive=precognitive,
    )
