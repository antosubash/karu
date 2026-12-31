"""Package registration for ``karu-monitor``."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from karu import Registrar, builder
from karu.brand import Brand, ThemeStylesheet
from karu.broadcast import BroadcastDispatched
from karu.cache import CacheEvent
from karu.console import CommandFinished
from karu.httpclient import HttpRequestFinished
from karu.mail import MailSent
from karu.middleware import MiddlewareStacks
from karu.queue import JobFailed, JobProcessed, JobProcessing
from karu.schedule import ScheduledTaskFailed, ScheduledTaskFinished, ScheduledTaskSkipped
from karu.session import StartSession
from karu.web import Errors
from karu.workflow import RunCancelled, RunCompleted, RunFailed

from karu_monitor.commands import ClearCommand, PauseCommand, PruneCommand, ResumeCommand
from karu_monitor.migrations import MIGRATIONS
from karu_monitor.routes import routes_at
from karu_monitor.rules import Rule, ability
from karu_monitor.settings import MonitorConfig, build_runtime_settings
from karu_monitor.watchers import (
    AUTH_EVENTS,
    MODEL_EVENTS,
    MonitorBuilder,
    MonitorRequestsMiddleware,
    on_auth_event,
    on_broadcast_dispatched,
    on_cache_event,
    on_command_finished,
    on_error,
    on_http_request_finished,
    on_job_failed,
    on_job_processed,
    on_job_processing,
    on_mail_sent,
    on_model_event,
    on_query,
    on_run_cancelled,
    on_run_completed,
    on_run_failed,
    on_task_failed,
    on_task_finished,
    on_task_skipped,
    wrap_logger,
)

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

        builder(r, MonitorBuilder)
        r.views("monitor", _HERE / "views")
        if not enabled:
            return

        r.vendor_assets("monitor", _HERE / "assets")
        r.middleware(_add_request_middleware)
        r.query_listeners(on_query)
        r.errors(Errors(report=on_error))
        r.log_handler(wrap_logger)
        r.listen(JobProcessing, on_job_processing)
        r.listen(JobProcessed, on_job_processed)
        r.listen(JobFailed, on_job_failed)
        r.listen(ScheduledTaskFinished, on_task_finished)
        r.listen(ScheduledTaskFailed, on_task_failed)
        r.listen(ScheduledTaskSkipped, on_task_skipped)
        r.listen(RunCompleted, on_run_completed)
        r.listen(RunFailed, on_run_failed)
        r.listen(RunCancelled, on_run_cancelled)
        for auth_evt in AUTH_EVENTS:
            r.listen(auth_evt, on_auth_event)
        for model_evt in MODEL_EVENTS:
            r.listen(model_evt, on_model_event)
        r.listen(HttpRequestFinished, on_http_request_finished)
        r.listen(MailSent, on_mail_sent)
        r.listen(CacheEvent, on_cache_event)
        r.listen(CommandFinished, on_command_finished)
        r.listen(BroadcastDispatched, on_broadcast_dispatched)
        r.bare(routes_at(self.path, self.session, stylesheet=stylesheet))
        if importlib.util.find_spec("croniter") is not None:
            r.schedule(_schedule_prune)


def _add_request_middleware(stacks: MiddlewareStacks) -> None:
    stacks.global_.prepend(MonitorRequestsMiddleware())


def _schedule_prune(schedule: Any) -> None:  # noqa: ANN401 - karu.schedule.Schedule
    schedule.command("monitor:prune").hourly().without_overlapping()
