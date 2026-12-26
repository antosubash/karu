"""Read a handler's source for what it validates, returns and raises.

The source is only read, never run. Plain functions of the app that the handler calls are read
too, a few calls deep. What the source doesn't tell stays unknown, and ``.openapi(...)`` can
declare it.
"""

from __future__ import annotations

import ast
import builtins
import inspect
import sys
import textwrap
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from karu._internal.annotations import declared_fields
from karu._internal.errors import HttpError
from karu.auth.policy import authorize
from karu.auth.via import require_user
from karu.openapi._chat import is_chat
from karu.validation.validator import validate_request
from karu.web.response import Response, abort, created, html, json_response, no_content, text

__all__ = ["HandlerFacts", "analyze_handler"]

_MAX_DEPTH = 3
_RESPONSE_BUILDERS = (json_response, text, html, Response)
_ERRORS_BY_METHOD: dict[str, int] = {
    "cursor_paginate": 400,
    "cursor_paginate_query": 400,
    "find_or_fail": 404,
    "first_or_fail": 404,
    "from_key": 404,
    "from_route": 404,
    "get_one": 404,
}
_CURSOR_PAGINATORS = frozenset({"cursor_paginate", "cursor_paginate_query"})


@dataclass(slots=True)
class HandlerFacts:
    """What a handler's source tells about its requests and responses."""

    body: type[Any] | None = None
    """The first model given to ``validate()``."""
    query: type[Any] | None = None
    """The first model given to ``validate_query()``."""
    cursors: set[str] = field(default_factory=set)
    """The query parameters that the handler gives to ``cursor_paginate()``."""
    unknown_body: bool = False
    unknown_query: bool = False
    returned: set[int] = field(default_factory=set)
    """Statuses of the responses that the handler returns."""
    unknown_return: bool = False
    raised: set[int] = field(default_factory=set)
    """Statuses of the errors that stop the handler."""
    chat: bool = False
    """True when the handler answers with ``karu.ai.chat()``."""


@dataclass(slots=True)
class _Function:
    """A parsed function and the names that its source can refer to."""

    fn: Any
    node: ast.FunctionDef | ast.AsyncFunctionDef
    names: Mapping[str, Any]
    assigned: dict[str, list[ast.expr | None]]
    """What each local name is bound to; None for a value that the source doesn't show."""
    body: list[ast.AST]

    def resolve(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            parent = self.resolve(node.value)
            return None if parent is None else _attribute(parent, node.attr)
        return None


def _attribute(owner: Any, name: str) -> Any:
    """Return an attribute that reading runs no code of the app for, else None."""
    missing = object()
    found = inspect.getattr_static(owner, name, missing)
    if inspect.ismemberdescriptor(found):  # a slot, which may be unset
        try:  # getattr() would go on to the class's __getattr__ for an unset slot
            return found.__get__(owner)
        except (AttributeError, TypeError):  # unset, or ``owner`` is the class itself
            return None
    runs_code = hasattr(found, "__get__") and not (
        inspect.isfunction(found) or isinstance(found, (classmethod, staticmethod))
    )
    if found is missing or runs_code:  # a property or __getattr__ may not be ready yet
        return None
    return getattr(owner, name)


def _walk_own_body(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Yield the nodes inside ``fn_node`` without descending into nested defs and classes."""
    stack: list[ast.AST] = list(reversed(fn_node.body))
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield current
        stack.extend(reversed(list(ast.iter_child_nodes(current))))


@dataclass(frozen=True, slots=True)
class _ParsedSource:
    node: ast.FunctionDef | ast.AsyncFunctionDef
    closure: Mapping[str, Any]
    body: list[ast.AST]
    assigned: dict[str, list[ast.expr | None]]
    param_names: tuple[str, ...]


type SourceCache = dict[Any, _ParsedSource | None]


def _parse_source(function: Any, cache: SourceCache | None) -> _ParsedSource | None:
    cacheable = False
    if cache is not None:
        try:
            if function in cache:
                return cache[function]
            cacheable = True
        except TypeError:
            cacheable = False
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        closure = inspect.getclosurevars(function).nonlocals
    except (OSError, TypeError, ValueError, SyntaxError):
        if cacheable and cache is not None:
            cache[function] = None
        return None
    node = next(
        (n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None
    )
    if node is None:
        if cacheable and cache is not None:
            cache[function] = None
        return None
    body = list(_walk_own_body(node))
    assigned: dict[str, list[ast.expr | None]] = {}
    plain: set[int] = set()
    for item in body:
        if isinstance(item, ast.Assign):
            targets, value = item.targets, item.value
        elif isinstance(item, (ast.AnnAssign, ast.NamedExpr)):
            targets, value = [item.target], item.value
        else:
            # Unpacking, ``for`` and ``with`` bind names too. A plain target is seen above.
            bound = isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
            if bound and id(item) not in plain:
                assigned.setdefault(item.id, []).append(None)
            continue
        for name in targets:
            if isinstance(name, ast.Name):
                plain.add(id(name))
                if value is not None:
                    assigned.setdefault(name.id, []).append(value)
    param_names = tuple(
        p.arg for p in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
    )
    parsed = _ParsedSource(node, closure, body, assigned, param_names)
    if cacheable and cache is not None:
        cache[function] = parsed
    return parsed


def _parse(
    fn: Any, arguments: Mapping[str, Any], cache: SourceCache | None = None
) -> _Function | None:
    target = inspect.unwrap(fn)
    function = getattr(target, "__func__", target)
    parsed = _parse_source(function, cache)
    if parsed is None:
        return None
    names = {
        **vars(builtins),
        **getattr(function, "__globals__", {}),
        **parsed.closure,
        **arguments,
    }
    for param_name in parsed.param_names:
        if param_name not in arguments:
            names.pop(param_name, None)
    if (owner := getattr(target, "__self__", None)) is not None and parsed.node.args.args:
        names[parsed.node.args.args[0].arg] = owner
    return _Function(target, parsed.node, names, parsed.assigned, parsed.body)


def _top_package(fn: Any) -> str:
    return str(getattr(fn, "__module__", "") or "").partition(".")[0]


def _is_app_function(fn: Any, handler_package: str) -> bool:
    """Return True for a function of the app, or of the package that the handler is in."""
    if not (inspect.isfunction(fn) or inspect.ismethod(fn)):
        return False
    package = _top_package(fn)
    if package == "karu" or package in sys.stdlib_module_names:
        return False
    if package == handler_package:
        return True
    code = getattr(inspect.unwrap(fn), "__code__", None)
    return code is not None and "-packages" not in code.co_filename


def _arguments(caller: _Function, call: ast.Call, fn: Any) -> dict[str, Any]:
    """Return the values of a call's arguments that are known, such as a model class."""
    try:
        bound = inspect.signature(fn).bind_partial(
            *call.args, **{kw.arg: kw.value for kw in call.keywords if kw.arg}
        )
    except (TypeError, ValueError):
        return {}
    values = {
        name: caller.resolve(node)
        for name, node in bound.arguments.items()
        if isinstance(node, ast.expr)
    }
    return {name: value for name, value in values.items() if value is not None}


def _constant_status(node: ast.expr | None) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    return None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _cursor_parameter(function: _Function, call: ast.Call) -> str | None:
    """Return the name in ``cursor=request.query_params.get(name)``, also through a variable."""
    value = _keyword(call, "cursor")
    if isinstance(value, ast.Name) and len(values := function.assigned.get(value.id, [])) == 1:
        value = values[0]
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.args:
        source, name = value.func, value.args[0]
        reads_query = source.attr == "get" and getattr(source.value, "attr", "") == "query_params"
        if reads_query and isinstance(name, ast.Constant) and isinstance(name.value, str):
            return name.value
    return None


class _Reader:
    def __init__(self, handler: Any, source_cache: SourceCache | None = None) -> None:
        self.facts = HandlerFacts()
        self.package = _top_package(inspect.unwrap(handler))
        self._seen: set[tuple[Any, ...]] = set()
        self._source_cache = source_cache

    def read(self, function: _Function, depth: int) -> None:
        """Collect the validation calls and errors of a function and of the ones it calls."""
        for node in function.body:
            if isinstance(node, ast.Await) and isinstance(node.value, ast.Call):
                self._validation(function, node.value)
            elif isinstance(node, ast.Raise) and node.exc is not None:
                self._raise(function, node.exc)
            elif isinstance(node, ast.Call):
                self._call(function, node, depth)

    def _validation(self, function: _Function, call: ast.Call) -> None:
        func = call.func
        attribute = func.attr if isinstance(func, ast.Attribute) else ""
        if (not attribute or attribute == validate_request.__name__) and (
            function.resolve(func) is validate_request
        ):
            flag = _keyword(call, "query_only")
            query_only = isinstance(flag, ast.Constant) and flag.value is True
            position, certain = 1, True
        elif attribute in ("validate", "validate_query"):
            query_only, position = attribute == "validate_query", 0
            receiver = getattr(func, "value", None)
            certain = query_only or (isinstance(receiver, ast.Name) and receiver.id == "request")
        else:
            return
        arg = call.args[position] if len(call.args) > position else _keyword(call, "cls")
        model = None if arg is None else function.resolve(arg)
        if model is not None and declared_fields(model):
            if query_only:
                self.facts.query = self.facts.query or model
            else:
                self.facts.body = self.facts.body or model
        elif arg is not None and model is None and certain:
            if query_only:
                self.facts.unknown_query = True
            else:
                self.facts.unknown_body = True

    def _raise(self, function: _Function, exc: ast.expr) -> None:
        call = exc if isinstance(exc, ast.Call) else None
        cls = function.resolve(call.func if call else exc)
        if not (isinstance(cls, type) and issubclass(cls, HttpError)):
            return
        given = _keyword(call, "status_code") if call else None
        status = cls.status_code if given is None else _constant_status(given)
        if status is not None:
            self.facts.raised.add(status)

    def _call(self, function: _Function, call: ast.Call, depth: int) -> None:
        func = call.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in _ERRORS_BY_METHOD:
            self.facts.raised.add(_ERRORS_BY_METHOD[name])
        if name in _CURSOR_PAGINATORS and (cursor := _cursor_parameter(function, call)):
            self.facts.cursors.add(cursor)
        target = function.resolve(func)
        if target is abort:
            status = _constant_status(call.args[0] if call.args else _keyword(call, "status"))
            if status is not None:
                self.facts.raised.add(status)
        elif target is authorize:
            self.facts.raised.add(403)
        elif target is require_user:
            self.facts.raised.add(401)
        elif (inner := self._follow(function, call, target, depth)) is not None:
            self.read(inner, depth + 1)

    def _follow(
        self, caller: _Function, call: ast.Call, target: Any, depth: int
    ) -> _Function | None:
        if depth >= _MAX_DEPTH or not _is_app_function(target, self.package):
            return None
        arguments = _arguments(caller, call, target)
        # The same helper can be given another model.
        key = (inspect.unwrap(target), *(id(value) for value in arguments.values()))
        if key in self._seen:
            return None
        self._seen.add(key)
        return _parse(target, arguments, self._source_cache)

    # Returned statuses

    def returns(self, function: _Function, depth: int) -> None:
        for node in function.body:
            if not isinstance(node, ast.Return):
                continue
            statuses = self._statuses(function, node.value, depth, frozenset())
            self.facts.returned.update(code for code in statuses if code is not None)
            if None in statuses:
                self.facts.unknown_return = True

    def _statuses(
        self, function: _Function, node: ast.expr | None, depth: int, names: frozenset[str]
    ) -> set[int | None]:
        """Return the statuses that an expression's response can have; None for unknown."""
        if isinstance(node, ast.Await):
            node = node.value
        if isinstance(node, ast.IfExp):
            return self._statuses(function, node.body, depth, names) | self._statuses(
                function, node.orelse, depth, names
            )
        if isinstance(node, ast.Name):
            if node.id in names:  # ``response = response.with_header(...)`` adds no status
                return set()
            if node.id not in function.assigned:
                return {None}
            found: set[int | None] = set()
            for value in function.assigned[node.id]:
                found |= self._statuses(function, value, depth, names | {node.id})
            # Nothing but itself: the first value came from where the source doesn't show it.
            return found if found or names else {None}
        if not isinstance(node, ast.Call):
            return {None}
        return self._call_statuses(function, node, depth, names)

    def _call_statuses(
        self, function: _Function, call: ast.Call, depth: int, names: frozenset[str]
    ) -> set[int | None]:
        func = call.func
        target = function.resolve(func)
        if target is created:
            return {201}
        if target is no_content:
            status: set[int | None] = {204}
            return status
        if target is abort:
            return set()
        if is_chat(func, function.resolve):
            self.facts.chat = True
            return {200}
        if any(target is builder for builder in _RESPONSE_BUILDERS):
            given = _keyword(call, "status")
            if given is None and target is Response and call.args:
                given = call.args[0]
            return {200 if given is None else _constant_status(given)}
        if isinstance(func, ast.Attribute) and func.attr == "with_status":
            return {_constant_status(call.args[0] if call.args else _keyword(call, "status"))}
        if isinstance(func, ast.Attribute) and func.attr.startswith(("with_", "without_")):
            return self._statuses(function, func.value, depth, names)
        if depth < _MAX_DEPTH and _is_app_function(target, self.package):
            inner = _parse(target, _arguments(function, call, target), self._source_cache)
            if inner is not None:
                found: set[int | None] = set()
                for node in inner.body:
                    if isinstance(node, ast.Return):
                        found |= self._statuses(inner, node.value, depth + 1, frozenset())
                if found - {None}:
                    return found
        # A function that passes a response on, such as ``remember(created(item))``.
        for arg in call.args:
            found = self._statuses(function, arg, depth, names)
            if found - {None}:
                return found
        return {None}


def analyze_handler(handler: Any, *, source_cache: SourceCache | None = None) -> HandlerFacts:
    """Return what ``handler``'s source tells, and nothing for a handler without source."""
    reader = _Reader(handler, source_cache=source_cache)
    function = _parse(handler, {}, source_cache)
    if function is None:
        return reader.facts
    reader.read(function, 0)
    reader.returns(function, 0)
    return reader.facts
