"""In-app activity inspector and health monitor for Karu applications."""

from karu_monitor.aggregates import (
    WINDOWS,
    LeaderboardRow,
    SeriesPoint,
    WindowSummary,
    clear_aggregates,
    prune_aggregates_before,
    window_summary,
)
from karu_monitor.migrations import MIGRATIONS
from karu_monitor.models import MonitorAggregate, MonitorBase, MonitorEntry, MonitorEntryTag
from karu_monitor.package import MonitorPackage
from karu_monitor.recorder import (
    BatchBuffer,
    PendingEntry,
    current_batch,
    flush_batch,
    recording_paused,
)
from karu_monitor.rules import Rule, anyone, no_one
from karu_monitor.settings import (
    MONITOR_AGGREGATE_DAYS,
    MONITOR_AGGREGATES_ENABLED,
    MONITOR_IGNORED_PATHS,
    MONITOR_MAX_PAYLOAD_BYTES,
    MONITOR_N_PLUS_ONE_THRESHOLD,
    MONITOR_RECORD_ERRORS,
    MONITOR_RECORDING,
    MONITOR_RETENTION_HOURS,
    MONITOR_SAMPLE_RATE,
    MONITOR_SLOW_QUERY_MS,
    MONITOR_SLOW_REQUEST_MS,
    MONITOR_WATCH_EXCEPTIONS,
    MONITOR_WATCH_QUERIES,
    MONITOR_WATCH_REQUESTS,
    MonitorConfig,
    RuntimeSettings,
)
from karu_monitor.store import clear_all, prune_before
from karu_monitor.watchers import MonitorBuilder

__all__ = [
    "MIGRATIONS",
    "MONITOR_AGGREGATES_ENABLED",
    "MONITOR_AGGREGATE_DAYS",
    "MONITOR_IGNORED_PATHS",
    "MONITOR_MAX_PAYLOAD_BYTES",
    "MONITOR_N_PLUS_ONE_THRESHOLD",
    "MONITOR_RECORDING",
    "MONITOR_RECORD_ERRORS",
    "MONITOR_RETENTION_HOURS",
    "MONITOR_SAMPLE_RATE",
    "MONITOR_SLOW_QUERY_MS",
    "MONITOR_SLOW_REQUEST_MS",
    "MONITOR_WATCH_EXCEPTIONS",
    "MONITOR_WATCH_QUERIES",
    "MONITOR_WATCH_REQUESTS",
    "WINDOWS",
    "BatchBuffer",
    "LeaderboardRow",
    "MonitorAggregate",
    "MonitorBase",
    "MonitorBuilder",
    "MonitorConfig",
    "MonitorEntry",
    "MonitorEntryTag",
    "MonitorPackage",
    "PendingEntry",
    "Rule",
    "RuntimeSettings",
    "SeriesPoint",
    "WindowSummary",
    "anyone",
    "clear_aggregates",
    "clear_all",
    "current_batch",
    "flush_batch",
    "no_one",
    "prune_aggregates_before",
    "prune_before",
    "recording_paused",
    "window_summary",
]
