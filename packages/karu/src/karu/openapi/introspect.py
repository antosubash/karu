"""Runtime AST and middleware introspection helpers for OpenAPI generation."""

from __future__ import annotations

import ast
import inspect
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from karu._internal.annotations import declared_fields
from karu.validation.validator import validate_request

__all__ = [
    "BEARER_SCHEME",
    "SESSION_SCHEME",
    "InferredValidation",
    "RouteMiddlewareHints",
    "infer_handler_validation",
    "inspect_route_middleware",
    "resolve_route_middleware",
]


@dataclass(frozen=True, slots=True)
class InferredValidation:
    """Models inferred from the validation calls in a handler's body."""

    body: type[Any] | None = None
    query: type[Any] | None = None


@dataclass(frozen=True, slots=True)
class RouteMiddlewareHints:
    """OpenAPI security and error-response hints derived from route middleware."""

    auth_schemes: tuple[str, ...] = ()
    """Alternatives: a request needs one of them."""
    throttled: bool = False
    precognitive: bool = False


BEARER_SCHEME = "bearerAuth"
SESSION_SCHEME = "sessionAuth"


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
        try:
            return getattr(parent, node.attr, None)
        except Exception:  # a property that isn't ready while the document is built
            return None
    return None


def _is_true(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _validation_call(
    call: ast.Call, resolve: Callable[[ast.AST], Any]
) -> tuple[bool, ast.AST | None] | None:
    """Return (query only, model argument) for a Karu validation call, else None."""
    keywords = {kw.arg: kw.value for kw in call.keywords}
    is_plain_name = isinstance(call.func, ast.Name)  # looking up any other could run properties
    named = isinstance(call.func, ast.Attribute) and call.func.attr == validate_request.__name__
    if (is_plain_name or named) and resolve(call.func) is validate_request:
        position, query_only = 1, _is_true(keywords.get("query_only"))
    elif isinstance(call.func, ast.Attribute) and call.func.attr in ("validate", "validate_query"):
        position, query_only = 0, call.func.attr == "validate_query"
    else:
        return None
    model = call.args[position] if len(call.args) > position else keywords.get("cls")
    return query_only, model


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
    """Find the models a handler validates: ``await request.validate(Model)`` and its variants."""
    target = inspect.unwrap(handler)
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

    models: dict[bool, type[Any]] = {}
    for node in _walk_own_body(fn_node):
        if not isinstance(node, ast.Await) or not isinstance(node.value, ast.Call):
            continue
        found = _validation_call(
            node.value, lambda expr: _resolve_ast_expr(expr, nonlocals, globals_ns)
        )
        query_only, arg = found or (False, None)
        if arg is None:
            continue
        model = _resolve_ast_expr(arg, nonlocals, globals_ns)
        if declared_fields(model):
            models.setdefault(query_only, model)

    return InferredValidation(body=models.get(False), query=models.get(True))


def resolve_route_middleware(app: Any, route: Any) -> tuple[Any, ...]:
    """Resolve the full middleware tuple (global + stack - without + route) for a route."""
    stacks = app._middleware
    stack_items = stacks.for_name(route.stack).without(route.without_middleware)
    return (*stacks.global_.items(), *stack_items, *route.middleware)


def _uses_session(authenticate: Any) -> bool:
    from karu.auth.guard import SessionGuard

    guard = getattr(authenticate, "_guard", None)  # None stands for the app's session guard
    return guard is None or isinstance(guard, SessionGuard)


def inspect_route_middleware(app: Any, route: Any) -> RouteMiddlewareHints:
    """Derive OpenAPI security and error-response hints from a route's resolved middleware."""
    from karu.auth.middleware import Authenticate
    from karu.auth.via import ViaGuard
    from karu.rate.middleware import Throttle
    from karu.validation.precognition import HandlePrecognition

    accepted: list[str] = []
    requires_auth = False
    throttled = False
    precognitive = route.precognitive

    for mw in resolve_route_middleware(app, route):
        if mw is Authenticate or isinstance(mw, Authenticate):
            if not requires_auth:  # else it accepts the user that via() has signed in
                accepted.append(SESSION_SCHEME if _uses_session(mw) else BEARER_SCHEME)
            requires_auth = True
        elif isinstance(mw, ViaGuard):
            accepted.append(BEARER_SCHEME)
            if mw.accepts_session:
                accepted.append(SESSION_SCHEME)
            requires_auth = requires_auth or not getattr(mw, "_optional", False)
        if isinstance(mw, Throttle) or mw is Throttle:
            throttled = True
        if isinstance(mw, HandlePrecognition) or mw is HandlePrecognition:
            precognitive = True

    return RouteMiddlewareHints(
        auth_schemes=tuple(dict.fromkeys(accepted)) if requires_auth else (),
        throttled=throttled,
        precognitive=precognitive,
    )
