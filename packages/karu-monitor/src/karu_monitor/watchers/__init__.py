"""Built-in and extensible watchers for ``karu-monitor``."""

from karu_monitor.watchers.auth import AUTH_EVENTS, on_auth_event
from karu_monitor.watchers.base import MonitorBuilder, TagProvider
from karu_monitor.watchers.broadcasts import on_broadcast_dispatched
from karu_monitor.watchers.cache import on_cache_event
from karu_monitor.watchers.commands import on_command_finished
from karu_monitor.watchers.exceptions import on_error
from karu_monitor.watchers.http_client import on_http_request_finished
from karu_monitor.watchers.jobs import on_job_failed, on_job_processed, on_job_processing
from karu_monitor.watchers.logs import wrap_logger
from karu_monitor.watchers.mail import on_mail_sent
from karu_monitor.watchers.models import MODEL_EVENTS, on_model_event
from karu_monitor.watchers.queries import on_query
from karu_monitor.watchers.requests import MonitorRequestsMiddleware
from karu_monitor.watchers.schedule import on_task_failed, on_task_finished, on_task_skipped
from karu_monitor.watchers.workflows import on_run_cancelled, on_run_completed, on_run_failed

__all__ = [
    "AUTH_EVENTS",
    "MODEL_EVENTS",
    "MonitorBuilder",
    "MonitorRequestsMiddleware",
    "TagProvider",
    "on_auth_event",
    "on_broadcast_dispatched",
    "on_cache_event",
    "on_command_finished",
    "on_error",
    "on_http_request_finished",
    "on_job_failed",
    "on_job_processed",
    "on_job_processing",
    "on_mail_sent",
    "on_model_event",
    "on_query",
    "on_run_cancelled",
    "on_run_completed",
    "on_run_failed",
    "on_task_failed",
    "on_task_finished",
    "on_task_skipped",
    "wrap_logger",
]
