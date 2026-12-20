"""Pulse persistence models (plain dataclasses over SQLAlchemy Core)."""

from __future__ import annotations

from dataclasses import field
from datetime import datetime
from typing import Annotated

from karu import model

__all__ = [
    "Alert",
    "AlertRule",
    "ApiKey",
    "Delivery",
    "Event",
    "EventSample",
    "Rollup",
    "WebhookEndpoint",
]


@model.dataclass(kw_only=True, slots=True, table="api_keys")
class ApiKey(model.Model):
    """Ingest credential; only the SHA-256 of the key is stored."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    key_hash: Annotated[str, model.hidden()]
    key_prefix: str
    rate_limit: int = 600
    active: bool = True
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="events")
class Event(model.Model):
    """A single raw metric data point."""

    id: Annotated[int | None, model.pk()] = None
    api_key_id: int
    event_uid: str
    metric: str
    value: float
    tags: Annotated[dict[str, object] | None, model.json_col()] = None
    ts: datetime
    bucket: datetime
    created_at: Annotated[datetime | None, model.created_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="event_samples")
class EventSample(model.Model):
    """Lottery-sampled raw ingest payload kept for debugging."""

    id: Annotated[int | None, model.pk()] = None
    api_key_id: int
    metric: str
    payload: Annotated[dict[str, object], model.json_col()] = field(default_factory=dict)
    created_at: Annotated[datetime | None, model.created_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="rollups")
class Rollup(model.Model):
    """Per-metric, per-minute aggregate."""

    id: Annotated[int | None, model.pk()] = None
    metric: str
    bucket: datetime
    count: int
    sum: float
    min: float
    max: float
    updated_at: datetime | None = None


@model.dataclass(kw_only=True, slots=True, table="alert_rules")
class AlertRule(model.Model):
    """Threshold rule evaluated against the latest rollup bucket of a metric."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    metric: str
    agg: str = "avg"
    op: str = "gt"
    threshold: float
    active: bool = True
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="webhook_endpoints")
class WebhookEndpoint(model.Model):
    """Subscriber URL receiving signed alert webhooks."""

    id: Annotated[int | None, model.pk()] = None
    name: str
    url: str
    secret: Annotated[str, model.encrypted(), model.hidden()]
    active: bool = True
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None


@model.dataclass(kw_only=True, slots=True, table="alerts")
class Alert(model.Model):
    """A fired alert."""

    id: Annotated[int | None, model.pk()] = None
    rule_id: int
    value: float
    bucket: datetime
    fired_at: datetime


@model.dataclass(kw_only=True, slots=True, table="deliveries")
class Delivery(model.Model):
    """Webhook delivery attempt tracking row (one per alert x endpoint)."""

    id: Annotated[int | None, model.pk()] = None
    alert_id: int
    endpoint_id: int
    status: str = "pending"
    attempts: int = 0
    last_status: int | None = None
    last_error: str | None = None
    delivered_at: datetime | None = None
    created_at: Annotated[datetime | None, model.created_at_col()] = None
    updated_at: Annotated[datetime | None, model.updated_at_col()] = None
