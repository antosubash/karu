"""Built-in HTTP, DB pool, and Queue metric collectors and /metrics route mounting."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from karu._internal.outbound import unwrap_secret
from karu._internal.routepattern import normalize_uri
from karu.metrics.config import MetricsConfig
from karu.metrics.registry import (
    PROMETHEUS_CONTENT_TYPE,
    Counter,
    Gauge,
    Histogram,
    MetricsRegistry,
)
from karu.web.response import Response, text

if TYPE_CHECKING:
    from karu.routing.router import Router
    from karu.web.request import Request

__all__ = [
    "BuiltinMetrics",
    "mount_metrics_route",
    "record_http_finish",
    "record_http_start",
    "record_queue_job",
    "setup_app_metrics",
]


# Seconds for all counts from one store. Prometheus gives a whole scrape 10 by default.
_STORE_TIMEOUT = 2.0
_STANDARD_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)


@dataclass(slots=True)
class BuiltinMetrics:
    """References to built-in instruments registered on an App's MetricsRegistry."""

    http_requests_total: Counter | None = None
    http_request_duration_seconds: Histogram | None = None
    http_requests_in_flight: Gauge | None = None
    db_pool_size: Gauge | None = None
    db_pool_checked_out: Gauge | None = None
    db_pool_overflow: Gauge | None = None
    queue_jobs_total: Counter | None = None
    queue_depth: Gauge | None = None
    queue_failed_jobs: Gauge | None = None
    known_queues: set[str] = field(default_factory=set)


def _safe_pool_stat(pool: Any, method_name: str) -> float | None:
    fn = getattr(pool, method_name, None)
    if not callable(fn):
        return None
    try:
        value = fn()
    except Exception:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _sample_engine_pool(
    engine: Any,
    connection_label: str,
    builtin: BuiltinMetrics,
) -> None:
    sync_engine = getattr(engine, "sync_engine", engine)
    pool = getattr(sync_engine, "pool", None)
    if pool is None:
        return
    if builtin.db_pool_size is not None and (size := _safe_pool_stat(pool, "size")) is not None:
        builtin.db_pool_size.set(size, connection=connection_label)
    if (
        builtin.db_pool_checked_out is not None
        and (checked_out := _safe_pool_stat(pool, "checkedout")) is not None
    ):
        builtin.db_pool_checked_out.set(checked_out, connection=connection_label)
    if (
        builtin.db_pool_overflow is not None
        and (overflow := _safe_pool_stat(pool, "overflow")) is not None
    ):
        # SQLAlchemy counts up from minus the pool's size.
        builtin.db_pool_overflow.set(max(0.0, overflow), connection=connection_label)


def _collect_db_pool_stats(app: Any, builtin: BuiltinMetrics) -> None:
    db = getattr(app, "_db", None)
    if db is None:
        return
    primary = getattr(db, "primary_engine", None)
    if primary is not None:
        _sample_engine_pool(primary, "primary", builtin)
    replicas = getattr(db, "read_engines", ()) or ()
    for idx, replica in enumerate(replicas):
        _sample_engine_pool(replica, f"replica_{idx}", builtin)


async def _report_count(
    gauge: Gauge, count: Awaitable[int], deadline: float, **labels: str
) -> None:
    """Report a count from the queue's store, or nothing if it isn't there by ``deadline``."""
    try:
        async with asyncio.timeout_at(deadline):
            gauge.set(float(await count), **labels)
    except Exception:
        gauge.remove(**labels)  # the last number may be wrong by now


async def _collect_queue_depth(app: Any, builtin: BuiltinMetrics) -> None:
    if builtin.queue_depth is None:
        return
    manager = app.queue
    builtin.known_queues.add(manager.default_queue)
    with contextlib.suppress(Exception):
        drv = manager.use()
        mem_queues = getattr(drv, "_queues", None)
        if isinstance(mem_queues, dict):
            for qname in mem_queues:
                if isinstance(qname, str) and qname:
                    builtin.known_queues.add(qname)
        pending_fn = getattr(drv, "pending_count", None)
        size_fn = getattr(drv, "size", None)
        depth_fn = pending_fn if callable(pending_fn) else size_fn if callable(size_fn) else None
        if depth_fn is None:
            return
        deadline = asyncio.get_running_loop().time() + _STORE_TIMEOUT
        if callable(getattr(drv, "counts", None)):
            await _report_all_depths(manager, builtin, builtin.queue_depth, deadline)
            return
        for qname in tuple(sorted(builtin.known_queues)):
            await _report_count(builtin.queue_depth, depth_fn(qname), deadline, queue=qname)


async def _report_all_depths(
    manager: Any, builtin: BuiltinMetrics, gauge: Gauge, deadline: float
) -> None:
    """Report every queue that has jobs, also those that this process never used."""
    try:
        async with asyncio.timeout_at(deadline):
            counts = await manager.counts()
    except Exception:
        for queue in builtin.known_queues:
            gauge.remove(queue=queue)  # the last number may be wrong by now
        return
    builtin.known_queues.update(counts)
    for queue in builtin.known_queues:
        found = counts.get(queue)
        gauge.set(float(found.waiting + found.delayed) if found else 0.0, queue=queue)


async def _collect_failed_jobs(app: Any, builtin: BuiltinMetrics) -> None:
    """Count the failed jobs in the default queue connection and in the shared ones.

    They are in a store, so every process reports the jobs that any worker failed.
    """
    if builtin.queue_failed_jobs is None:
        return
    from karu.queue._manager_helpers import is_shared_driver

    manager = app.queue
    deadline = asyncio.get_running_loop().time() + _STORE_TIMEOUT
    counts = []
    for name in manager.driver_names():
        driver = manager.use(name)
        if name != manager.default_connection and not is_shared_driver(driver):
            continue
        # Without ``failed_count()``, every scrape would read all the failed jobs.
        if callable(count := getattr(driver, "failed_count", None)):
            counts.append(
                _report_count(builtin.queue_failed_jobs, count(), deadline, connection=name)
            )
    # Together, because each is another store: one that hangs must not use up the others' time.
    await asyncio.gather(*counts)


def setup_app_metrics(app: Any, config: MetricsConfig) -> tuple[MetricsRegistry, BuiltinMetrics]:
    """Create a per-App MetricsRegistry and register built-in instruments/collectors."""
    registry = MetricsRegistry()
    builtin = BuiltinMetrics()

    if config.include_http:
        builtin.http_requests_total = registry.counter(
            "karu_http_requests_total",
            "Total HTTP requests handled by Karu.",
            label_names=("method", "route", "status"),
        )
        builtin.http_request_duration_seconds = registry.histogram(
            "karu_http_request_duration_seconds",
            "HTTP request latency in seconds.",
            label_names=("method", "route"),
        )
        builtin.http_requests_in_flight = registry.gauge(
            "karu_http_requests_in_flight",
            "Number of HTTP requests currently in flight.",
        )

    if config.include_db:
        builtin.db_pool_size = registry.gauge(
            "karu_db_pool_size",
            "Configured database connection pool size.",
            label_names=("connection",),
        )
        builtin.db_pool_checked_out = registry.gauge(
            "karu_db_pool_checked_out",
            "Number of database connections currently checked out from the pool.",
            label_names=("connection",),
        )
        builtin.db_pool_overflow = registry.gauge(
            "karu_db_pool_overflow",
            "Number of open database connections beyond the pool size.",
            label_names=("connection",),
        )
        registry.register_collector(lambda: _collect_db_pool_stats(app, builtin))

    if config.include_queue:
        builtin.queue_jobs_total = registry.counter(
            "karu_queue_jobs_total",
            "Total queue jobs by queue name and status.",
            label_names=("queue", "status"),
        )
        builtin.queue_depth = registry.gauge(
            "karu_queue_depth",
            "Current number of pending jobs in a queue.",
            label_names=("queue",),
        )
        builtin.queue_failed_jobs = registry.gauge(
            "karu_queue_failed_jobs",
            "Number of failed jobs that a queue connection has stored.",
            label_names=("connection",),
        )
        registry.register_collector(lambda: _collect_queue_depth(app, builtin))
        registry.register_collector(lambda: _collect_failed_jobs(app, builtin))

    return registry, builtin


def record_http_start(app: Any) -> bool:
    """Increment in-flight HTTP gauge if HTTP metrics are enabled on ``app``."""
    builtin: BuiltinMetrics | None = getattr(app, "_builtin_metrics", None)
    if builtin is None or builtin.http_requests_in_flight is None:
        return False
    builtin.http_requests_in_flight.inc()
    return True


def record_http_finish(
    app: Any,
    *,
    method: str,
    route_pattern: str,
    status: int,
    duration_seconds: float,
    decrement_in_flight: bool = True,
) -> None:
    """Record completed HTTP request metrics using matched route pattern (never raw path)."""
    builtin: BuiltinMetrics | None = getattr(app, "_builtin_metrics", None)
    if builtin is None:
        return
    if decrement_in_flight and builtin.http_requests_in_flight is not None:
        builtin.http_requests_in_flight.dec()
    route_label = route_pattern if route_pattern else "unmatched"
    method_label = method.upper()
    if method_label not in _STANDARD_HTTP_METHODS:
        method_label = "OTHER"
    if builtin.http_requests_total is not None:
        builtin.http_requests_total.inc(method=method_label, route=route_label, status=str(status))
    if builtin.http_request_duration_seconds is not None:
        builtin.http_request_duration_seconds.observe(
            max(0.0, duration_seconds), method=method_label, route=route_label
        )


def record_queue_job(app: Any, queue: str, status: str, count: int = 1) -> None:
    """Increment ``karu_queue_jobs_total`` and remember queue name for depth sampling."""
    if app is None or count <= 0:
        return
    builtin: BuiltinMetrics | None = getattr(app, "_builtin_metrics", None)
    if builtin is None or builtin.queue_jobs_total is None:
        return
    qname = queue or "default"
    builtin.known_queues.add(qname)
    builtin.queue_jobs_total.inc(float(count), queue=qname, status=status)


def mount_metrics_route(router: Router, config: MetricsConfig) -> None:
    """Mount the Prometheus /metrics endpoint on the bare stack (excluded from OpenAPI)."""
    metrics_path = normalize_uri(config.path)
    expected_token = unwrap_secret(config.auth_token) if config.auth_token is not None else None

    async def _serve_metrics(request: Request) -> Response:
        if expected_token is not None:
            token = request.bearer_token()
            if token is None or not hmac.compare_digest(
                token.encode("utf-8"), expected_token.encode("utf-8")
            ):
                return text("Unauthorized", status=401).with_header("WWW-Authenticate", "Bearer")
        registry: MetricsRegistry | None = getattr(request.app, "metrics", None)
        body = await registry.render_async() if registry is not None else ""
        return text(body, status=200).with_header("Content-Type", PROMETHEUS_CONTENT_TYPE)

    def _register(r: Router) -> None:
        r.get(metrics_path, _serve_metrics).openapi(include_in_schema=False)

    router.stack("bare").group(_register)
