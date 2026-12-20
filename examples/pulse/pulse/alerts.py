"""Alert rule evaluation (runs after each rollup) and webhook fan-out."""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import Any

from karu import date, db, log, model, once_for, task
from karu.event import dispatch
from pulse.domain import AlertTriggered
from pulse.models import Alert, AlertRule
from pulse.runtime import current_app
from pulse.settings import PulseSettings

__all__ = ["breached", "evaluate_rules", "load_rule", "rule_value"]

_OPS: dict[str, Callable[[float, float], bool]] = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
}


def rule_value(rule: AlertRule, row: dict[str, Any]) -> float:
    count = int(row["count"])
    match rule.agg:
        case "avg":
            return float(row["sum"]) / count if count else 0.0
        case "sum":
            return float(row["sum"])
        case "min":
            return float(row["min"])
        case "max":
            return float(row["max"])
        case _:
            return float(count)


def breached(rule: AlertRule, value: float) -> bool:
    return _OPS[rule.op](value, rule.threshold)


@once_for
async def load_rule(rule_id: int) -> AlertRule | None:
    """Per-unit memoized rule lookup shared by evaluation and fan-out."""
    return await model.find(AlertRule, rule_id)


async def _latest_bucket(metric: str) -> dict[str, Any] | None:
    return await (
        db.table("rollups").where("metric", metric).order_by("bucket", "desc").limit(1).first()
    )


async def _evaluate_one(rule: AlertRule) -> int | None:
    """Evaluate ``rule``; return the new alert id when it fired."""
    row = await _latest_bucket(rule.metric)
    if row is None:
        return None
    value = rule_value(rule, row)
    if not breached(rule, value):
        return None
    app = current_app()
    settings = app.services_of(PulseSettings)
    # Cache ``add`` is atomic (SET NX on Redis): only one process wins the cooldown slot.
    if not await app.cache.add(f"alert-cooldown:{rule.id}", 1, settings.alert_cooldown):
        return None
    alert = await model.create(
        Alert,
        {"rule_id": rule.id, "value": value, "bucket": row["bucket"], "fired_at": date.now()},
    )
    log.with_(rule_id=rule.id, metric=rule.metric)
    log.info("alert.fired", value=value, threshold=rule.threshold)
    if alert.id is None or rule.id is None:
        return None
    await dispatch(
        AlertTriggered(alert_id=alert.id, rule_id=rule.id, metric=rule.metric, value=value)
    )
    return alert.id


async def evaluate_rules() -> list[int]:
    """Evaluate all active rules concurrently (bounded structured concurrency)."""
    rules = await model.query(AlertRule).where("active", True).get()
    fired = await task.map(rules, _evaluate_one, concurrency=4)
    return [a for a in fired if a is not None]
