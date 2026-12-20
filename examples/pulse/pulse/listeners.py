"""Event listeners: usage counters, queued alert fan-out, and exhausted-delivery bookkeeping."""

from __future__ import annotations

from karu import db, log, model
from karu.event import ListenerRegistration
from karu.queue import JobFailed
from pulse.domain import AlertTriggered, EventsIngested
from pulse.jobs import DeliverWebhook, mark_delivery_failed
from pulse.models import Delivery, WebhookEndpoint
from pulse.runtime import current_app

__all__ = ["LISTENERS", "count_usage", "fan_out_alert"]


async def count_usage(event: EventsIngested) -> None:
    """Shared-cache usage counters per key (Redis in production, so cross-process)."""
    cache = current_app().cache
    await cache.increment(f"usage:{event.api_key_id}:events", event.accepted)
    await cache.increment("usage:total:events", event.accepted)


async def fan_out_alert(event: AlertTriggered) -> None:
    """Runs on the queue worker: one Delivery row + one DeliverWebhook job per endpoint."""
    endpoints = await model.query(WebhookEndpoint).where("active", True).get()
    if not endpoints:
        log.info("alert.fanout.no_endpoints", alert_id=event.alert_id)
        return
    # Jobs default to after_commit=True: they only reach Redis once the rows are committed.
    async with db.transaction():
        for endpoint in endpoints:
            delivery = await model.create(
                Delivery,
                {"alert_id": event.alert_id, "endpoint_id": endpoint.id, "status": "pending"},
            )
            if delivery.id is not None:
                await current_app().queue.dispatch(DeliverWebhook(delivery_id=delivery.id))
    log.info("alert.fanout", alert_id=event.alert_id, endpoints=len(endpoints))


LISTENERS = (
    (EventsIngested, count_usage),
    ListenerRegistration(
        AlertTriggered,
        fan_out_alert,
        queued=True,
        queue="alerts",
        name="pulse.alert.fan_out",
        after_commit=False,
    ),
    (JobFailed, mark_delivery_failed),
)
