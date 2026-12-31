"""Package registration for ``karu-monitor``."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from karu import Registrar, builder, require_app
from karu.brand import Brand, ThemeStylesheet
from karu.middleware import MiddlewareStacks
from karu.session import StartSession
from karu.web import Errors

from karu_monitor.commands import ClearCommand, PauseCommand, PruneCommand, ResumeCommand
from karu_monitor.migrations import MIGRATIONS
from karu_monitor.routes import routes_at
from karu_monitor.rules import Rule, ability
from karu_monitor.settings import MonitorConfig, build_runtime_settings
from karu_monitor.watchers import MonitorBuilder, MonitorRequestsMiddleware, on_error, on_query

__all__ = ["MonitorPackage"]

_HERE = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class MonitorPackage:
    """In-app activity inspector and health monitor.

    Add with ``Options(packages=(MonitorPackage(),))``.

    Only boot-time options live here and in ``MONITOR_ENABLED``. Everything else is a runtime
    setting under ``karu.settings`` (editable live at ``/monitor/settings``).
    """

    path: str = "/monitor"
    """Mount path for the monitor UI."""

    can_view: Rule | None = None
    """Who may view ``/monitor``. ``None`` allows local dev only and denies all other envs."""

    can_manage: Rule | None = None
    """Who may change monitor settings or clear entries. Defaults to ``can_view``."""

    session: StartSession = field(default_factory=StartSession)
    """Session middleware matching the app's session store."""

    brand: Brand | None = None
    """Optional brand override for ``/monitor`` pages."""

    def register(self, r: Registrar) -> None:
        enabled = r.env.bool_("MONITOR_ENABLED", True)
        base = "/" + self.path.strip("/") if self.path.strip("/") else ""
        is_local = r.config.app.env == "local"
        is_local_or_testing = r.config.app.env in ("local", "testing")

        runtime_defs = build_runtime_settings(is_local_or_testing=is_local_or_testing)
        for defn in runtime_defs:
            r.setting(defn)

        stylesheet = (
            ThemeStylesheet.from_tokens(self.brand.tokens, path=f"{base}/_theme.css")
            if self.brand is not None
            else None
        )
        view_ability = ability(self.can_view) if self.can_view is not None else None
        manage_rule = self.can_manage if self.can_manage is not None else self.can_view
        manage_ability = ability(manage_rule) if manage_rule is not None else None

        cfg = MonitorConfig(
            enabled=enabled,
            path=base,
            can_view=view_ability,
            can_manage=manage_ability,
            brand=self.brand,
            stylesheet=stylesheet,
            is_local=is_local,
            runtime_keys=tuple(d.key for d in runtime_defs),
        )
        r.services(cfg)
        r.migrations(*MIGRATIONS)
        r.commands(PruneCommand(), ClearCommand(), PauseCommand(), ResumeCommand())

        ext = builder(r, MonitorBuilder)
        if not enabled:
            return

        r.views("monitor", _HERE / "views")
        r.vendor_assets("monitor", _HERE / "assets")
        r.middleware(_add_request_middleware)
        r.query_listeners(on_query)
        r.errors(Errors(report=on_error))
        r.bare(routes_at(self.path, self.session, stylesheet=stylesheet))
        r.on_startup(_register_custom_watchers(ext, r))


def _add_request_middleware(stacks: MiddlewareStacks) -> None:
    stacks.global_.prepend(MonitorRequestsMiddleware())


def _register_custom_watchers(ext: MonitorBuilder, r: Registrar) -> Any:  # noqa: ANN401
    def _on_startup() -> None:
        require_app("karu_monitor")
        for watcher in ext.watchers:
            watcher.register(r)

    return _on_startup
