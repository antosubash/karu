"""Static route-table inspection and template/handler route reference checks."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from karu.auth import (
    Authenticate,
    RedirectIfAuthenticated,
    RequireVerifiedEmail,
    ViaGuard,
)
from karu.rate import Throttle
from karu.session import ValidateCSRFToken
from karu.verify.types import RouteSummary, VerifyReport
from karu.web.form import match_path_patterns

if TYPE_CHECKING:
    from karu.app import App
    from karu.routing.matcher import CompiledRoute

__all__ = [
    "INTERNAL_PATHS",
    "INTERNAL_PREFIXES",
    "SKIP_URIS",
    "WRITE_METHODS",
    "CompiledRouteInfo",
    "audit_routes",
    "check_route_references",
    "collect_route_infos",
]

WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
SKIP_URIS: tuple[str, ...] = ("/build/{path:path}", "/storage/{path:path}")
INTERNAL_PREFIXES: tuple[str, ...] = ("/_karu/", "/vendor/")
INTERNAL_PATHS: frozenset[str] = frozenset(
    {"/up", "/ready", "/offline", "/sw.js", "/manifest.webmanifest"}
)
_JINJA_ROUTE_RE = re.compile(r"""\broute\(\s*(['"])([a-zA-Z0-9_.-]+)\1""")
_ROUTE_CALL_NAMES: frozenset[str] = frozenset({"route", "route_path", "redirect_route", "url_for"})


@dataclass(frozen=True, slots=True)
class CompiledRouteInfo:
    """A compiled route paired with its resolved live middleware instances."""

    route: CompiledRoute
    middleware: tuple[Any, ...]
    internal_paths: frozenset[str] = INTERNAL_PATHS

    @property
    def uri(self) -> str:
        return self.route.pattern.raw

    @property
    def methods(self) -> tuple[str, ...]:
        return self.route.methods

    @property
    def name(self) -> str:
        return self.route.name

    @property
    def stack(self) -> str:
        return self.route.stack

    @property
    def is_internal(self) -> bool:
        return (
            self.uri in self.internal_paths
            or self.uri.startswith(INTERNAL_PREFIXES)
            or self.uri in SKIP_URIS
        )

    @property
    def requires_auth(self) -> bool:
        return any(
            isinstance(m, Authenticate) or (isinstance(m, ViaGuard) and not m.is_optional)
            for m in self.middleware
        )

    @property
    def requires_verified(self) -> bool:
        return any(isinstance(m, RequireVerifiedEmail) for m in self.middleware)

    @property
    def is_guest_only(self) -> bool:
        return any(isinstance(m, RedirectIfAuthenticated) for m in self.middleware)

    @property
    def has_csrf(self) -> bool:
        return any(
            isinstance(m, ValidateCSRFToken) and not match_path_patterns(self.uri, m._except)
            for m in self.middleware
        )

    @property
    def is_csrf_exempt(self) -> bool:
        return any(
            isinstance(m, ValidateCSRFToken) and match_path_patterns(self.uri, m._except)
            for m in self.middleware
        )

    @property
    def has_throttle(self) -> bool:
        return any(isinstance(m, Throttle) for m in self.middleware)

    def to_summary(self) -> RouteSummary:
        return RouteSummary(
            methods=self.methods,
            uri=self.uri,
            name=self.name,
            stack=self.stack,
            is_internal=self.is_internal,
            requires_auth=self.requires_auth,
            requires_verified=self.requires_verified,
            is_guest_only=self.is_guest_only,
            has_csrf=self.has_csrf,
            has_throttle=self.has_throttle,
        )


def collect_route_infos(app: App) -> list[CompiledRouteInfo]:
    """Collect compiled HTTP routes with their resolved global + stack + route middleware."""
    mw_stacks = app._middleware
    global_items = mw_stacks.global_.items() if mw_stacks is not None else ()
    extra_internal = {
        p for p in (app.options.routes.health, app.options.routes.ready) if isinstance(p, str) and p
    }
    internal_paths = INTERNAL_PATHS | extra_internal
    infos: list[CompiledRouteInfo] = []
    for route in app._router.routes:
        if "WEBSOCKET" in route.methods:
            continue
        stack_items: tuple[Any, ...] = ()
        if mw_stacks is not None:
            stack_items = mw_stacks.for_name(route.stack).without(route.without_middleware)
        infos.append(
            CompiledRouteInfo(
                route=route,
                middleware=(*global_items, *stack_items, *route.middleware),
                internal_paths=internal_paths,
            )
        )
    return infos


def audit_routes(routes: list[CompiledRouteInfo], report: VerifyReport) -> None:
    """Check compiled routes for missing CSRF protection on state-changing web routes."""
    report.checks_run += 1
    for info in routes:
        if info.is_internal:
            continue
        writes = [m for m in info.methods if m in WRITE_METHODS]
        if writes and info.stack == "web" and not info.has_csrf and not info.is_csrf_exempt:
            report.add(
                "error",
                "missing-csrf",
                f"{','.join(writes)} {info.uri}",
                "State-changing web route has no ValidateCSRFToken middleware.",
            )


def check_route_references(app: App, root: Path, report: VerifyReport) -> None:
    """Verify static ``route(...)`` / ``redirect_route(...)`` calls resolve to registered routes."""
    named = set(app._router._named.keys())
    app_dir = root / "app"
    if app_dir.is_dir():
        for py_file in sorted(app_dir.rglob("*.py")):
            _scan_python_route_refs(py_file, root, named, report)

    views_dir = root / "resources" / "views"
    if views_dir.is_dir():
        for tpl in sorted(views_dir.rglob("*.html")):
            _scan_template_route_refs(tpl, root, named, report)


def _scan_python_route_refs(
    py_file: Path,
    root: Path,
    named: set[str],
    report: VerifyReport,
) -> None:
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    except (SyntaxError, OSError):
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name: str | None = None
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            func_name = node.func.attr
        if func_name not in _ROUTE_CALL_NAMES:
            continue
        if (
            node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            ref = node.args[0].value
            report.checks_run += 1
            if ref not in named:
                rel = py_file.relative_to(root).as_posix()
                report.add(
                    "error",
                    "missing-route-ref",
                    f"{rel}:{node.lineno}",
                    f"{func_name}({ref!r}) references an unregistered route name.",
                )


def _scan_template_route_refs(
    tpl: Path,
    root: Path,
    named: set[str],
    report: VerifyReport,
) -> None:
    try:
        text = tpl.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return
    for match in _JINJA_ROUTE_RE.finditer(text):
        ref = match.group(2)
        report.checks_run += 1
        if ref not in named:
            line = text[: match.start()].count("\n") + 1
            rel = tpl.relative_to(root).as_posix()
            report.add(
                "error",
                "missing-route-ref",
                f"{rel}:{line}",
                f"Template calls route({ref!r}), which is not registered.",
            )
