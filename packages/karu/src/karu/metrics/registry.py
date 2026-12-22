"""Zero-dependency per-App Prometheus metrics registry and text exposition formatter."""

from __future__ import annotations

import inspect
import math
import re
import threading
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any, cast

__all__ = [
    "DEFAULT_HTTP_BUCKETS",
    "PROMETHEUS_CONTENT_TYPE",
    "Counter",
    "Gauge",
    "Histogram",
    "MetricsRegistry",
]

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

DEFAULT_HTTP_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
)

_METRIC_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

type CollectorFn = Callable[[], Awaitable[None] | None]


def _validate_metric_name(name: str) -> str:
    if not isinstance(name, str) or not _METRIC_NAME_RE.match(name):
        raise ValueError(f"Invalid Prometheus metric name: {name!r}.")
    return name


def _validate_label_names(
    label_names: Sequence[str], *, forbid_le: bool = False
) -> tuple[str, ...]:
    seen: set[str] = set()
    validated: list[str] = []
    for label in label_names:
        if not isinstance(label, str) or not _LABEL_NAME_RE.match(label) or label.startswith("__"):
            raise ValueError(f"Invalid Prometheus label name: {label!r}.")
        if forbid_le and label == "le":
            raise ValueError("Histogram label name 'le' is reserved for bucket bounds.")
        if label in seen:
            raise ValueError(f"Duplicate Prometheus label name: {label!r}.")
        seen.add(label)
        validated.append(label)
    return tuple(validated)


def _escape_help(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\n", "\\n")


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_number(value: float | int) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == 0.0:
        return "0"
    return f"{value:g}"


def _format_labels(
    label_names: tuple[str, ...],
    label_values: tuple[str, ...],
    extra: tuple[tuple[str, str], ...] = (),
) -> str:
    pairs = [
        f'{name}="{_escape_label_value(val)}"'
        for name, val in (*zip(label_names, label_values, strict=True), *extra)
    ]
    if not pairs:
        return ""
    return "{" + ",".join(pairs) + "}"


def _normalize_label_values(
    label_names: tuple[str, ...], labels: dict[str, Any]
) -> tuple[str, ...]:
    if not label_names:
        if labels:
            unexpected = ", ".join(sorted(labels))
            raise ValueError(f"Unexpected labels for unlabeled metric: {unexpected}.")
        return ()
    missing = [name for name in label_names if name not in labels]
    if missing:
        raise ValueError(f"Missing required metric labels: {', '.join(missing)}.")
    extra = [name for name in labels if name not in label_names]
    if extra:
        raise ValueError(f"Unexpected metric labels: {', '.join(sorted(extra))}.")
    return tuple(str(labels[name]) for name in label_names)


class Counter:
    """Monotonically increasing Prometheus counter metric."""

    metric_type = "counter"

    def __init__(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> None:
        self.name = _validate_metric_name(name)
        self.help_text = help_text
        self.label_names = _validate_label_names(label_names)
        self._lock = threading.Lock()
        self._values: dict[tuple[str, ...], float] = {}
        if not self.label_names:
            self._values[()] = 0.0

    def inc(self, amount: float = 1.0, **labels: Any) -> None:
        if amount < 0 or math.isnan(amount):
            raise ValueError("Counter increment must be a non-negative finite number.")
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + float(amount)

    def value(self, **labels: Any) -> float:
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            return self._values.get(key, 0.0)

    def render_lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} {self.metric_type}",
        ]
        for key, val in items:
            lbl = _format_labels(self.label_names, key)
            lines.append(f"{self.name}{lbl} {_format_number(val)}")
        return lines


class Gauge:
    """Prometheus gauge metric supporting set, increment, and decrement."""

    metric_type = "gauge"

    def __init__(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> None:
        self.name = _validate_metric_name(name)
        self.help_text = help_text
        self.label_names = _validate_label_names(label_names)
        self._lock = threading.Lock()
        self._values: dict[tuple[str, ...], float] = {}
        if not self.label_names:
            self._values[()] = 0.0

    def set(self, value: float, **labels: Any) -> None:
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            self._values[key] = float(value)

    def inc(self, amount: float = 1.0, **labels: Any) -> None:
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + float(amount)

    def dec(self, amount: float = 1.0, **labels: Any) -> None:
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) - float(amount)

    def value(self, **labels: Any) -> float:
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            return self._values.get(key, 0.0)

    def render_lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} {self.metric_type}",
        ]
        for key, val in items:
            lbl = _format_labels(self.label_names, key)
            lines.append(f"{self.name}{lbl} {_format_number(val)}")
        return lines


class Histogram:
    """Prometheus histogram metric with cumulative buckets, sum, and count."""

    metric_type = "histogram"

    def __init__(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
        buckets: Iterable[float] = DEFAULT_HTTP_BUCKETS,
    ) -> None:
        self.name = _validate_metric_name(name)
        self.help_text = help_text
        self.label_names = _validate_label_names(label_names, forbid_le=True)
        parsed: list[float] = []
        for raw in buckets:
            bound = float(raw)
            if math.isnan(bound) or math.isinf(bound):
                raise ValueError("Histogram buckets must be finite numbers.")
            parsed.append(bound)
        if not parsed:
            raise ValueError("Histogram requires at least one finite bucket bound.")
        sorted_buckets = tuple(sorted(set(parsed)))
        self.buckets: tuple[float, ...] = sorted_buckets
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, ...], list[int]] = {}
        self._totals: dict[tuple[str, ...], int] = {}
        self._sums: dict[tuple[str, ...], float] = {}

    def observe(self, value: float, **labels: Any) -> None:
        sample = float(value)
        if math.isnan(sample):
            return
        key = _normalize_label_values(self.label_names, labels)
        with self._lock:
            bucket_counts = self._counts.get(key)
            if bucket_counts is None:
                bucket_counts = [0] * len(self.buckets)
                self._counts[key] = bucket_counts
                self._totals[key] = 0
                self._sums[key] = 0.0
            for idx, bound in enumerate(self.buckets):
                if sample <= bound:
                    bucket_counts[idx] += 1
            self._totals[key] += 1
            self._sums[key] += sample

    def render_lines(self) -> list[str]:
        with self._lock:
            keys = sorted(self._totals)
            snapshot = [
                (key, list(self._counts[key]), self._totals[key], self._sums[key]) for key in keys
            ]
        lines = [
            f"# HELP {self.name} {_escape_help(self.help_text)}",
            f"# TYPE {self.name} {self.metric_type}",
        ]
        for key, bucket_counts, total_count, total_sum in snapshot:
            for bound, count in zip(self.buckets, bucket_counts, strict=True):
                lbl = _format_labels(self.label_names, key, extra=(("le", _format_number(bound)),))
                lines.append(f"{self.name}_bucket{lbl} {count}")
            inf_lbl = _format_labels(self.label_names, key, extra=(("le", "+Inf"),))
            lines.append(f"{self.name}_bucket{inf_lbl} {total_count}")
            base_lbl = _format_labels(self.label_names, key)
            lines.append(f"{self.name}_sum{base_lbl} {_format_number(total_sum)}")
            lines.append(f"{self.name}_count{base_lbl} {total_count}")
        return lines


class MetricsRegistry:
    """Per-App Prometheus metrics registry with zero global state."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._metrics: dict[str, Counter | Gauge | Histogram] = {}
        self._collectors: list[CollectorFn] = []

    def _register[M: (Counter, Gauge, Histogram)](self, metric: M) -> M:
        with self._lock:
            existing = self._metrics.get(metric.name)
            if existing is not None:
                if type(existing) is not type(metric) or existing.label_names != metric.label_names:
                    raise ValueError(
                        f"Metric {metric.name!r} already registered with incompatible signature."
                    )
                return cast(M, existing)
            self._metrics[metric.name] = metric
            return metric

    def counter(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> Counter:
        return self._register(Counter(name, help_text, label_names=label_names))

    def gauge(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
    ) -> Gauge:
        return self._register(Gauge(name, help_text, label_names=label_names))

    def histogram(
        self,
        name: str,
        help_text: str,
        label_names: Sequence[str] = (),
        buckets: Iterable[float] = DEFAULT_HTTP_BUCKETS,
    ) -> Histogram:
        return self._register(Histogram(name, help_text, label_names=label_names, buckets=buckets))

    def get(self, name: str) -> Counter | Gauge | Histogram | None:
        with self._lock:
            return self._metrics.get(name)

    def register_collector(self, collector: CollectorFn) -> None:
        """Register a sync or async callback invoked before each scrape render."""
        with self._lock:
            self._collectors.append(collector)

    def render(self) -> str:
        """Render all registered metrics in Prometheus text exposition format (0.0.4)."""
        with self._lock:
            metrics = list(self._metrics.values())
        blocks = ["\n".join(metric.render_lines()) for metric in metrics]
        if not blocks:
            return ""
        return "\n".join(blocks) + "\n"

    async def render_async(self) -> str:
        """Run all registered scrape collectors, then render Prometheus text exposition."""
        with self._lock:
            collectors = list(self._collectors)
        for collector in collectors:
            result = collector()
            if inspect.isawaitable(result):
                await result
        return self.render()
