"""Core data models, configuration, and scenario protocol for ``karu.verify``."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from karu.testing.client import TestClient

__all__ = [
    "Finding",
    "PageSnapshot",
    "RouteSummary",
    "Severity",
    "VerifyConfig",
    "VerifyReport",
    "VerifyScenario",
]

type Severity = Literal["error", "warn"]


@dataclass(frozen=True, slots=True)
class Finding:
    """A single issue discovered during framework-level verification."""

    severity: Severity
    category: str
    target: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "category": self.category,
            "target": self.target,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    """Desktop + mobile browser capture and runtime diagnostics for a single page."""

    path: str
    actor: str
    status: int
    title: str
    desktop_png_b64: str
    mobile_png_b64: str
    console_errors: tuple[str, ...] = ()
    page_errors: tuple[str, ...] = ()
    network_errors: tuple[str, ...] = ()
    broken_images: tuple[str, ...] = ()
    desktop_overflow_px: int = 0
    mobile_overflow_px: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "actor": self.actor,
            "status": self.status,
            "title": self.title,
            "console_errors": list(self.console_errors),
            "page_errors": list(self.page_errors),
            "network_errors": list(self.network_errors),
            "broken_images": list(self.broken_images),
            "desktop_overflow_px": self.desktop_overflow_px,
            "mobile_overflow_px": self.mobile_overflow_px,
        }


@dataclass(frozen=True, slots=True)
class RouteSummary:
    """Compact summary of a compiled route for capability manifests and JSON output."""

    methods: tuple[str, ...]
    uri: str
    name: str
    stack: str
    is_internal: bool = False
    requires_auth: bool = False
    requires_verified: bool = False
    is_guest_only: bool = False
    has_csrf: bool = False
    has_throttle: bool = False

    def badges(self) -> tuple[str, ...]:
        tags: list[str] = []
        if self.requires_auth:
            tags.append("auth")
        if self.requires_verified:
            tags.append("verified")
        if self.is_guest_only:
            tags.append("guest")
        if self.has_csrf:
            tags.append("csrf")
        if self.has_throttle:
            tags.append("throttle")
        return tuple(tags)

    def to_dict(self) -> dict[str, Any]:
        return {
            "methods": list(self.methods),
            "uri": self.uri,
            "name": self.name,
            "stack": self.stack,
            "internal": self.is_internal,
            "badges": list(self.badges()),
        }


@runtime_checkable
class VerifyScenario(Protocol):
    """Protocol for app- or package-defined verification scenarios."""

    name: str

    async def run(self, client: TestClient, report: VerifyReport) -> None:
        """Seed state and run scenario-specific checks against ``client``."""
        ...


@dataclass(frozen=True, slots=True)
class VerifyConfig:
    """Configuration and opt-outs for ``karu.verify``."""

    exempt_structure: tuple[str, ...] = ()
    exempt_checks: tuple[tuple[str, str], ...] = ()
    skip_uris: tuple[str, ...] = ()
    scenarios: tuple[VerifyScenario, ...] = ()
    check_structure: bool = True


@dataclass(slots=True)
class VerifyReport:
    """Structured result of running ``verify_app()``."""

    findings: list[Finding] = field(default_factory=list)
    checks_run: int = 0
    routes: list[RouteSummary] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    jobs: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    seeded_actors: list[str] = field(default_factory=list)
    browser_paths: list[str] = field(default_factory=list)
    snapshots: list[PageSnapshot] = field(default_factory=list)
    report_path: str | None = None
    duration_ms: float = 0.0

    def add(self, severity: Severity, category: str, target: str, message: str) -> None:
        self.findings.append(Finding(severity, category, target, message))

    def add_browser_path(self, path: str) -> None:
        """Register an additional URL path (e.g. a seeded detail page) for ``--browser``."""
        normalized = path if path.startswith("/") else f"/{path}"
        if normalized not in self.browser_paths:
            self.browser_paths.append(normalized)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warn"]

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def passed(self, *, strict: bool = False) -> bool:
        return len(self.errors) == 0 and (not strict or len(self.warnings) == 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checks_run": self.checks_run,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "snapshot_count": len(self.snapshots),
            "report_path": self.report_path,
            "duration_ms": round(self.duration_ms, 1),
            "manifest": {
                "packages": list(self.packages),
                "tables": list(self.tables),
                "actors": ["guest", *self.seeded_actors],
                "jobs": list(self.jobs),
                "commands": list(self.commands),
                "route_count": len(self.routes),
                "app_route_count": sum(1 for r in self.routes if not r.is_internal),
                "routes": [r.to_dict() for r in self.routes if not r.is_internal],
            },
            "snapshots": [s.to_dict() for s in self.snapshots],
            "findings": [f.to_dict() for f in self.findings],
        }

    def format_manifest(self) -> str:
        app_routes = [r for r in self.routes if not r.is_internal]
        by_group: dict[str, list[RouteSummary]] = defaultdict(list)
        for route in app_routes:
            if route.uri.startswith("/admin"):
                group = "admin"
            elif route.uri.startswith(("/teams", "/invitations", "/join")):
                group = "teams"
            else:
                group = route.stack
            by_group[group].append(route)

        actors = ", ".join(["guest", *self.seeded_actors])
        lines = [
            "Capability Manifest:",
            f"  Packages : {', '.join(self.packages) or '(none)'}",
            f"  Tables   : {', '.join(self.tables) or '(none)'}",
            f"  Actors   : {actors}",
            (
                f"  Routes   : {len(app_routes)} app/package "
                f"(+ {len(self.routes) - len(app_routes)} internal)"
            ),
        ]
        for group in sorted(by_group):
            items = by_group[group]
            lines.append(f"    [{group}] ({len(items)})")
            for route in items:
                methods = ",".join(m for m in route.methods if m != "HEAD") or ",".join(
                    route.methods
                )
                badges = route.badges()
                badge_text = f" [{', '.join(badges)}]" if badges else ""
                lines.append(
                    f"      {methods:6s} {route.uri:36s} {route.name or '(unnamed)'}{badge_text}"
                )
        return "\n".join(lines)

    def format_summary(self, *, include_manifest: bool = False) -> str:
        status = "PASS" if self.ok else "FAIL"
        snap_part = f" | Snapshots: {len(self.snapshots)}" if self.snapshots else ""
        lines = [
            (
                f"[{status}] Routes: {len(self.routes)} | Checks: {self.checks_run}"
                f"{snap_part} | Errors: {len(self.errors)} | Warnings: {len(self.warnings)} | "
                f"Time: {self.duration_ms:.0f} ms"
            )
        ]
        if self.report_path:
            lines.append(f"Report: {self.report_path}")
        if include_manifest:
            lines.append(self.format_manifest())
        if self.findings:
            lines.append("Findings:")
            for finding in self.findings:
                lines.append(
                    f"  [{finding.severity.upper()}] ({finding.category}) "
                    f"{finding.target}: {finding.message}"
                )
        return "\n".join(lines)
