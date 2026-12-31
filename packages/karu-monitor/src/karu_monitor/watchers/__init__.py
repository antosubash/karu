"""Built-in and extensible watchers for ``karu-monitor``."""

from karu_monitor.watchers.base import MonitorBuilder, TagProvider, Watcher
from karu_monitor.watchers.exceptions import on_error
from karu_monitor.watchers.queries import on_query
from karu_monitor.watchers.requests import MonitorRequestsMiddleware

__all__ = [
    "MonitorBuilder",
    "MonitorRequestsMiddleware",
    "TagProvider",
    "Watcher",
    "on_error",
    "on_query",
]
