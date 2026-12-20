"""Pydantic request schemas (JSON bodies and query strings)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator

from karu.validation import Sometimes

__all__ = [
    "EventIn",
    "EventListQuery",
    "IngestRequest",
    "KeyCreate",
    "RollupQuery",
    "RuleCreate",
    "RulePatch",
    "ShareRequest",
    "StreamQuery",
    "WebhookCreate",
]

METRIC_PATTERN = r"^[A-Za-z0-9_.:\-/]{1,120}$"


class EventIn(BaseModel):
    """One metric data point."""

    event_id: str | None = Field(default=None, max_length=64)
    metric: str = Field(pattern=METRIC_PATTERN)
    value: float
    ts: datetime | None = None
    unit: str | None = Field(default=None, max_length=16)
    tags: dict[str, str] | None = None

    @field_validator("tags")
    @classmethod
    def _limit_tags(cls, tags: dict[str, str] | None) -> dict[str, str] | None:
        if tags is not None and len(tags) > 16:
            raise ValueError("at most 16 tags per event")
        return tags


class IngestRequest(BaseModel):
    events: list[EventIn] = Field(min_length=1, max_length=1000)


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    rate_limit: int = Field(default=600, ge=1, le=1_000_000)


class RuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    metric: str = Field(pattern=METRIC_PATTERN)
    agg: Literal["avg", "sum", "min", "max", "count"] = "avg"
    op: Literal["gt", "gte", "lt", "lte"] = "gt"
    threshold: float


class RulePatch(BaseModel):
    """PATCH body: omitted keys are left untouched (``Sometimes`` distinguishes omitted/null)."""

    name: Sometimes[str] = Sometimes()
    threshold: Sometimes[float] = Sometimes()
    active: Sometimes[bool] = Sometimes()


class WebhookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: HttpUrl
    secret: str = Field(min_length=8, max_length=200)


class ShareRequest(BaseModel):
    metric: str | None = Field(default=None, pattern=METRIC_PATTERN)
    ttl_seconds: int | None = Field(default=None, ge=10, le=7 * 86400)
    limit: int | None = Field(default=None, ge=1, le=10_000)


class RollupQuery(BaseModel):
    metric: str | None = Field(default=None, pattern=METRIC_PATTERN)
    since: datetime | None = None
    limit: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None


class EventListQuery(BaseModel):
    metric: str | None = Field(default=None, pattern=METRIC_PATTERN)
    limit: int = Field(default=50, ge=1, le=500)
    cursor: str | None = None


class StreamQuery(BaseModel):
    """SSE options: ``limit`` ends the stream after N rollup frames (handy for scripts/tests)."""

    limit: int | None = Field(default=None, ge=1, le=10_000)
    snapshot: bool = True
