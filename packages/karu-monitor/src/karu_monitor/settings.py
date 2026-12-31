"""Boot-time configuration and runtime ``karu.settings`` definitions for ``karu-monitor``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from karu import require_app
from karu.auth import Ability
from karu.brand import Brand, ThemeStylesheet
from karu.settings import Setting

__all__ = [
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
    "MONITOR_WATCH_AUTH",
    "MONITOR_WATCH_BROADCASTS",
    "MONITOR_WATCH_CACHE",
    "MONITOR_WATCH_COMMANDS",
    "MONITOR_WATCH_EXCEPTIONS",
    "MONITOR_WATCH_HTTP_CLIENT",
    "MONITOR_WATCH_JOBS",
    "MONITOR_WATCH_LOGS",
    "MONITOR_WATCH_MAIL",
    "MONITOR_WATCH_MODELS",
    "MONITOR_WATCH_QUERIES",
    "MONITOR_WATCH_REQUESTS",
    "MONITOR_WATCH_SCHEDULE",
    "MONITOR_WATCH_WORKFLOWS",
    "MonitorConfig",
    "RuntimeSettings",
    "build_runtime_settings",
    "read_runtime_settings",
]


def _check_sample_rate(value: float) -> None:
    if not (0.0 <= value <= 1.0):
        raise ValueError("Sample rate must be between 0.0 and 1.0.")


def _check_positive_int(minimum: int, label: str) -> Any:  # noqa: ANN401
    def _validate(value: int) -> None:
        if value < minimum:
            raise ValueError(f"{label} must be at least {minimum}.")

    return _validate


MONITOR_RECORDING: Setting[bool] = Setting(
    key="monitor.recording",
    default=True,
    label="Recording enabled",
    description="Pause or resume recording activity entries without restarting.",
    group="monitor",
)
MONITOR_SAMPLE_RATE: Setting[float] = Setting(
    key="monitor.sample_rate",
    default=1.0,
    label="Sample rate",
    description="Fraction (0.0 to 1.0) of normal requests and batches recorded in full detail.",
    group="monitor",
    validator=_check_sample_rate,
)
MONITOR_RECORD_ERRORS: Setting[bool] = Setting(
    key="monitor.record_errors",
    default=True,
    label="Always record errors",
    description="Always store 5xx responses and uncaught exceptions even when sampled down.",
    group="monitor",
)
MONITOR_SLOW_REQUEST_MS: Setting[int] = Setting(
    key="monitor.slow_request_ms",
    default=500,
    label="Slow request threshold (ms)",
    description="Flag and record HTTP requests slower than this duration.",
    group="monitor",
    validator=_check_positive_int(1, "Slow request threshold"),
)
MONITOR_SLOW_QUERY_MS: Setting[int] = Setting(
    key="monitor.slow_query_ms",
    default=100,
    label="Slow query threshold (ms)",
    description="Flag and record SQL queries slower than this duration.",
    group="monitor",
    validator=_check_positive_int(1, "Slow query threshold"),
)
MONITOR_N_PLUS_ONE_THRESHOLD: Setting[int] = Setting(
    key="monitor.n_plus_one_threshold",
    default=5,
    label="N+1 duplicate query threshold",
    description="Number of identical normalized SQL queries in one batch before flagging N+1.",
    group="monitor",
    validator=_check_positive_int(2, "N+1 threshold"),
)
MONITOR_MAX_PAYLOAD_BYTES: Setting[int] = Setting(
    key="monitor.max_payload_bytes",
    default=65536,
    label="Max payload size (bytes)",
    description="Maximum size of stored request/response payloads and SQL text before truncation.",
    group="monitor",
    validator=_check_positive_int(1024, "Max payload size"),
)
MONITOR_IGNORED_PATHS: Setting[str] = Setting(
    key="monitor.ignored_paths",
    default="/up,/ready,/metrics",
    label="Ignored path prefixes",
    description="Comma-separated URL path prefixes skipped by the HTTP watcher.",
    group="monitor",
)
MONITOR_RETENTION_HOURS: Setting[int] = Setting(
    key="monitor.retention_hours",
    default=24,
    label="Retention window (hours)",
    description="Hours to keep detailed activity entries when monitor:prune runs.",
    group="monitor",
    validator=_check_positive_int(1, "Retention window"),
)
MONITOR_AGGREGATES_ENABLED: Setting[bool] = Setting(
    key="monitor.aggregates_enabled",
    default=True,
    label="Production aggregates enabled",
    description=(
        "Maintain time-bucketed throughput, error rate, and slowest leaderboards "
        "even when sampling is 0%."
    ),
    group="monitor",
)
MONITOR_AGGREGATE_DAYS: Setting[int] = Setting(
    key="monitor.aggregate_days",
    default=7,
    label="Aggregate retention (days)",
    description="Days to keep time-bucketed aggregate rollups when monitor:prune runs.",
    group="monitor",
    validator=_check_positive_int(1, "Aggregate retention"),
)
MONITOR_WATCH_REQUESTS: Setting[bool] = Setting(
    key="monitor.watch_requests",
    default=True,
    label="Watch HTTP requests",
    description="Record incoming HTTP requests and response metadata.",
    group="monitor",
)
MONITOR_WATCH_QUERIES: Setting[bool] = Setting(
    key="monitor.watch_queries",
    default=True,
    label="Watch SQL queries",
    description="Record executed SQL queries with slow and N+1 detection.",
    group="monitor",
)
MONITOR_WATCH_EXCEPTIONS: Setting[bool] = Setting(
    key="monitor.watch_exceptions",
    default=True,
    label="Watch exceptions",
    description="Record reported exceptions with grouped stack traces.",
    group="monitor",
)
MONITOR_WATCH_JOBS: Setting[bool] = Setting(
    key="monitor.watch_jobs",
    default=True,
    label="Watch queue jobs",
    description="Record queued job executions and failures.",
    group="monitor",
)
MONITOR_WATCH_SCHEDULE: Setting[bool] = Setting(
    key="monitor.watch_schedule",
    default=True,
    label="Watch scheduled tasks",
    description="Record scheduled task completions, skips, and failures.",
    group="monitor",
)
MONITOR_WATCH_WORKFLOWS: Setting[bool] = Setting(
    key="monitor.watch_workflows",
    default=True,
    label="Watch workflows",
    description="Record durable workflow completions, cancellations, and failures.",
    group="monitor",
)
MONITOR_WATCH_AUTH: Setting[bool] = Setting(
    key="monitor.watch_auth",
    default=True,
    label="Watch auth events",
    description="Record sign-ins, failed logins, throttles, and 2FA security events.",
    group="monitor",
)
MONITOR_WATCH_LOGS: Setting[bool] = Setting(
    key="monitor.watch_logs",
    default=True,
    label="Watch warning/error logs",
    description="Record WARNING, ERROR, and CRITICAL structured log entries.",
    group="monitor",
)
MONITOR_WATCH_MODELS: Setting[bool] = Setting(
    key="monitor.watch_models",
    default=False,
    label="Watch ORM model events",
    description="Opt-in watcher recording model creates, updates, deletes, and restores.",
    group="monitor",
)
MONITOR_WATCH_HTTP_CLIENT: Setting[bool] = Setting(
    key="monitor.watch_http_client",
    default=True,
    label="Watch outgoing HTTP",
    description="Record outbound karu.httpclient requests, status codes, and latency.",
    group="monitor",
)
MONITOR_WATCH_MAIL: Setting[bool] = Setting(
    key="monitor.watch_mail",
    default=True,
    label="Watch sent mail",
    description="Record delivered emails with subject, recipients, and scrubbed preview.",
    group="monitor",
)
MONITOR_WATCH_CACHE: Setting[bool] = Setting(
    key="monitor.watch_cache",
    default=True,
    label="Watch cache operations",
    description="Record cache hits, misses, writes, and forgets.",
    group="monitor",
)
MONITOR_WATCH_COMMANDS: Setting[bool] = Setting(
    key="monitor.watch_commands",
    default=True,
    label="Watch console commands",
    description="Record CLI command executions, exit codes, and duration.",
    group="monitor",
)
MONITOR_WATCH_BROADCASTS: Setting[bool] = Setting(
    key="monitor.watch_broadcasts",
    default=True,
    label="Watch broadcasts",
    description="Record published WebSocket broadcast events and channels.",
    group="monitor",
)


def build_runtime_settings(*, is_local_or_testing: bool) -> tuple[Setting[Any], ...]:
    """Return the runtime ``Setting`` definitions registered on ``karu.settings``.

    In ``local`` and ``testing`` environments, ``monitor.sample_rate`` defaults to ``1.0`` so
    everything is captured out of the box. In production/staging it defaults to ``0.0`` (errors
    and slow operations only) until an operator raises it from ``/monitor/settings``.
    """
    sample_rate = Setting(
        key=MONITOR_SAMPLE_RATE.key,
        default=1.0 if is_local_or_testing else 0.0,
        label=MONITOR_SAMPLE_RATE.label,
        description=MONITOR_SAMPLE_RATE.description,
        group=MONITOR_SAMPLE_RATE.group,
        validator=MONITOR_SAMPLE_RATE.validator,
    )
    return (
        MONITOR_RECORDING,
        MONITOR_AGGREGATES_ENABLED,
        sample_rate,
        MONITOR_RECORD_ERRORS,
        MONITOR_SLOW_REQUEST_MS,
        MONITOR_SLOW_QUERY_MS,
        MONITOR_N_PLUS_ONE_THRESHOLD,
        MONITOR_MAX_PAYLOAD_BYTES,
        MONITOR_IGNORED_PATHS,
        MONITOR_RETENTION_HOURS,
        MONITOR_AGGREGATE_DAYS,
        MONITOR_WATCH_REQUESTS,
        MONITOR_WATCH_QUERIES,
        MONITOR_WATCH_EXCEPTIONS,
        MONITOR_WATCH_JOBS,
        MONITOR_WATCH_SCHEDULE,
        MONITOR_WATCH_WORKFLOWS,
        MONITOR_WATCH_AUTH,
        MONITOR_WATCH_LOGS,
        MONITOR_WATCH_MODELS,
        MONITOR_WATCH_HTTP_CLIENT,
        MONITOR_WATCH_MAIL,
        MONITOR_WATCH_CACHE,
        MONITOR_WATCH_COMMANDS,
        MONITOR_WATCH_BROADCASTS,
    )


@dataclass(frozen=True, slots=True)
class MonitorConfig:
    """Boot-time configuration registered as a per-App service."""

    enabled: bool
    path: str
    can_view: Ability[Any] | None
    can_manage: Ability[Any] | None
    brand: Brand | None
    stylesheet: ThemeStylesheet | None
    is_local: bool
    runtime_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    """Snapshot of all ``monitor.*`` runtime settings for the current unit of work."""

    recording: bool
    aggregates_enabled: bool
    sample_rate: float
    record_errors: bool
    slow_request_ms: int
    slow_query_ms: int
    n_plus_one_threshold: int
    max_payload_bytes: int
    ignored_paths: tuple[str, ...]
    retention_hours: int
    aggregate_days: int
    watch_requests: bool
    watch_queries: bool
    watch_exceptions: bool
    watch_jobs: bool
    watch_schedule: bool
    watch_workflows: bool
    watch_auth: bool
    watch_logs: bool
    watch_models: bool
    watch_http_client: bool
    watch_mail: bool
    watch_cache: bool
    watch_commands: bool
    watch_broadcasts: bool


async def read_runtime_settings() -> RuntimeSettings:
    """Read the current runtime settings snapshot from ``app.settings``."""
    manager = require_app("karu_monitor").settings
    raw_ignored = str(await manager.get(MONITOR_IGNORED_PATHS))
    ignored = tuple(p.strip() for p in raw_ignored.split(",") if p.strip())
    return RuntimeSettings(
        recording=bool(await manager.get(MONITOR_RECORDING)),
        aggregates_enabled=bool(await manager.get(MONITOR_AGGREGATES_ENABLED)),
        sample_rate=float(await manager.get(MONITOR_SAMPLE_RATE)),
        record_errors=bool(await manager.get(MONITOR_RECORD_ERRORS)),
        slow_request_ms=int(await manager.get(MONITOR_SLOW_REQUEST_MS)),
        slow_query_ms=int(await manager.get(MONITOR_SLOW_QUERY_MS)),
        n_plus_one_threshold=int(await manager.get(MONITOR_N_PLUS_ONE_THRESHOLD)),
        max_payload_bytes=int(await manager.get(MONITOR_MAX_PAYLOAD_BYTES)),
        ignored_paths=ignored,
        retention_hours=int(await manager.get(MONITOR_RETENTION_HOURS)),
        aggregate_days=int(await manager.get(MONITOR_AGGREGATE_DAYS)),
        watch_requests=bool(await manager.get(MONITOR_WATCH_REQUESTS)),
        watch_queries=bool(await manager.get(MONITOR_WATCH_QUERIES)),
        watch_exceptions=bool(await manager.get(MONITOR_WATCH_EXCEPTIONS)),
        watch_jobs=bool(await manager.get(MONITOR_WATCH_JOBS)),
        watch_schedule=bool(await manager.get(MONITOR_WATCH_SCHEDULE)),
        watch_workflows=bool(await manager.get(MONITOR_WATCH_WORKFLOWS)),
        watch_auth=bool(await manager.get(MONITOR_WATCH_AUTH)),
        watch_logs=bool(await manager.get(MONITOR_WATCH_LOGS)),
        watch_models=bool(await manager.get(MONITOR_WATCH_MODELS)),
        watch_http_client=bool(await manager.get(MONITOR_WATCH_HTTP_CLIENT)),
        watch_mail=bool(await manager.get(MONITOR_WATCH_MAIL)),
        watch_cache=bool(await manager.get(MONITOR_WATCH_CACHE)),
        watch_commands=bool(await manager.get(MONITOR_WATCH_COMMANDS)),
        watch_broadcasts=bool(await manager.get(MONITOR_WATCH_BROADCASTS)),
    )
